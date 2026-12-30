import os
from datetime import datetime, timezone
from typing import Optional
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from backend.infrastructure.database.session import get_db
from backend.core.config import settings
from backend.domain.models import User, Session, AdminUserRole, AdminRole, AdminRolePermission, AdminPermission, DriverProfile
from backend.infrastructure.security.crypto import decode_jwt_token

security_scheme = HTTPBearer(auto_error=True)

async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security_scheme),
    db: AsyncSession = Depends(get_db),
    request: Request = None,
) -> User:
    token = credentials.credentials
    try:
        payload = decode_jwt_token(token)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid, expired, or malformed authentication credentials.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user_id = payload.get("sub")
    session_id = payload.get("session_id")
    token_type = payload.get("token_type", "access")
    if not user_id or not session_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token claims.")
    if token_type != "access":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token type for API access. Access token required.")

    # High-performance distributed revocation check via Redis (single multi-key EXISTS RTT)
    from backend.infrastructure.cache.redis_client import redis_client
    if await redis_client.exists(f"revoked_session:{session_id}", f"revoked_user:{user_id}"):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session has been revoked.")

    # Validate active unrevoked, unexpired session and active user in a single JOIN query
    now = datetime.now(timezone.utc)
    auth_stmt = (
        select(Session, User)
        .join(User, User.id == Session.user_id)
        .where(
            Session.id == session_id,
            Session.user_id == user_id,
            Session.is_revoked == False,
        )
    )
    row = (await db.execute(auth_stmt)).first()
    if not row:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session has expired or was revoked.")

    active_session, user = row
    if active_session.expires_at:
        exp = active_session.expires_at if active_session.expires_at.tzinfo else active_session.expires_at.replace(tzinfo=timezone.utc)
        if exp <= now:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session has expired or was revoked.")

    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User account is inactive or not found.")

    if request is not None:
        request.state.user = user
        request.state.session_id = session_id
    return user

async def get_current_active_user(user: User = Depends(get_current_user)) -> User:
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account is inactive."
        )
    return user

def require_role(required_role: str):
    async def role_checker(user: User = Depends(get_current_user)) -> User:
        user_role = (user.role or "").strip().lower()
        if required_role == "admin" and user_role in ["admin", "superadmin", "super administrator"]:
            return user
        if user_role != required_role.lower() and user_role not in ["admin", "superadmin", "super administrator"]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied. Requires '{required_role}' authorization."
            )
        return user
    return role_checker

async def get_current_customer(user: User = Depends(require_role("customer"))) -> User:
    return user


def _is_pending_vehicle_inspection_route(method: str, path: str) -> bool:
    """Allow only the driver's own vehicle-inspection lifecycle while KYC is pending."""
    normalized_path = (path or "").rstrip("/")
    marker = "/drivers/vehicle-inspections"
    marker_index = normalized_path.rfind(marker)
    if marker_index < 0:
        return False

    suffix = normalized_path[marker_index + len(marker):]
    if not suffix.startswith("/"):
        return False
    segments = suffix[1:].split("/")
    if any(not segment for segment in segments):
        return False

    http_method = (method or "").upper()
    if segments == ["start"]:
        return http_method == "POST"
    if segments == ["current"]:
        return http_method == "GET"
    if len(segments) == 1:
        return http_method == "GET"  # service + route enforce inspection ownership
    if len(segments) == 2 and segments[1] == "submit":
        return http_method == "POST"
    if len(segments) == 2 and segments[1] == "photos":
        return http_method == "POST"
    if (
        len(segments) == 4
        and segments[1] == "photos"
        and segments[3] in {"signed-url", "content"}
    ):
        return http_method == "GET"
    return False


# REPLACE lines 79-98 in backend/api/deps.py with:

async def get_current_driver(
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
) -> User:
    """
    Enforces driver identity and KYC approval before operational access.
    Pending drivers receive only the narrowly-scoped onboarding and vehicle-inspection
    capabilities needed to complete the admin approval workflow.
    """
    user_role = (user.role or "").strip().lower()
    if user_role not in ["driver", "admin", "superadmin", "super administrator"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access restricted: User is not registered as a chauffeur."
        )

    stmt = select(DriverProfile).where(DriverProfile.user_id == user.id)
    res = await db.execute(stmt)
    driver_prof = res.scalar_one_or_none()

    if not driver_prof:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No chauffeur profile found for this account."
        )

    approval_status = (driver_prof.approval_status or "").strip().upper()
    if approval_status == "SUSPENDED":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Chauffeur account is suspended.",
        )

    path = getattr(request.url, "path", "") if request else ""
    method = getattr(request, "method", "").upper() if request else ""
    normalized_path = path.rstrip("/")
    # Pending drivers may inspect their assigned vehicle and complete evidence submission,
    # but cannot switch online or access ride/dispatch/payment operations.
    is_pending_profile_read = (
        method == "GET" and normalized_path.endswith("/drivers/profile")
    )
    is_vehicle_onboarding_route = normalized_path.endswith("/drivers/vehicle")
    is_pending_availability_read = (
        method == "GET" and normalized_path.endswith("/drivers/availability")
    )
    # Read-only assigned-vehicle lookup is part of onboarding; activating or
    # switching a vehicle remains an operational action and stays blocked.
    is_pending_driver_vehicle_list_read = (
        method == "GET" and normalized_path.endswith("/driver-onboarding/vehicles")
    )
    is_pending_inspection_route = _is_pending_vehicle_inspection_route(method, normalized_path)
    allow_pending = (
        is_pending_profile_read
        or is_vehicle_onboarding_route
        or is_pending_availability_read
        or is_pending_driver_vehicle_list_read
        or is_pending_inspection_route
        or any(p in normalized_path for p in ["/documents", "/onboarding", "/preferences", "/device-token"])
    )
    if not allow_pending and approval_status != "APPROVED":
        # Preserve the established availability API error contract. Other denied
        # Pending-driver actions keep the general non-operational explanation.
        is_online_toggle = (
            method == "POST" and normalized_path.endswith("/drivers/availability")
        )
        denial_detail = (
            f"Driver must be approved before going online. "
            f"Current approval status: {approval_status or 'UNKNOWN'}."
            if is_online_toggle
            else f"Chauffeur account is not operational (Status: {approval_status or 'UNKNOWN'})."
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=denial_detail,
        )

    return user

_ADMIN_PERMISSION_PATHS = {
    ("GET", "/admin/users"): "admin.users.read",
    ("PUT", "/admin/users/{user_id}/status"): "admin.users.suspend",
    ("POST", "/admin/users/bulk-status"): "admin.bulk.execute",
    ("POST", "/admin/users/{user_id}/roles"): "admin.roles.manage",
    ("GET", "/admin/roles"): "admin.roles.manage",
    ("GET", "/admin/roles/permissions"): "admin.roles.manage",
    ("POST", "/admin/roles"): "admin.roles.manage",
    ("PUT", "/admin/roles/{role_id}"): "admin.roles.manage",
    ("GET", "/admin/sessions"): "admin.sessions.manage",
    ("DELETE", "/admin/sessions/{session_id}"): "admin.sessions.manage",
    ("GET", "/admin/drivers"): "admin.drivers.read",
    ("PUT", "/admin/drivers/{driver_id}/approval"): "admin.drivers.approve",
    ("GET", "/admin/drivers/{driver_id}/documents"): "admin.drivers.documents",
    ("GET", "/admin/drivers/{driver_id}/safety-review"): "admin.drivers.safety_review",
    ("GET", "/admin/drivers/{driver_id}/safety-verifications"): "admin.drivers.safety_review",
    ("POST", "/admin/drivers/{driver_id}/safety-verifications"): "admin.drivers.safety_review",
    ("PUT", "/admin/driver-safety-verifications/{verification_id}/review"): "admin.drivers.safety_review",
    ("PUT", "/admin/driver-safety-verifications/{verification_id}/revoke"): "admin.drivers.approve",
    ("PUT", "/admin/drivers/{driver_id}/documents/{document_id}"): "admin.drivers.documents",
    ("GET", "/admin/driver-documents/{document_id}/content"): "admin.drivers.documents",
    ("PUT", "/admin/driver-documents/{document_id}/review"): "admin.drivers.documents",
    ("GET", "/admin/rejection-templates"): "admin.drivers.approve",
    ("POST", "/admin/rejection-templates"): "admin.drivers.approve",
    ("GET", "/admin/rides"): "admin.rides.read",
    ("GET", "/admin/rides/{ride_id}"): "admin.rides.read",
    ("POST", "/admin/rides/{ride_id}/assign"): "admin.rides.assign",
    ("POST", "/admin/rides/{ride_id}/cancel"): "admin.rides.cancel",
    ("GET", "/admin/fares"): "admin.fares.read",
    ("POST", "/admin/fares"): "admin.fares.draft",
    ("PUT", "/admin/fares/category/{category_id}"): "admin.fares.manage",
    ("POST", "/admin/fares/surge"): "admin.fares.manage",
    ("POST", "/admin/fares/{rule_id}/approve"): "admin.fares.approve",
    ("POST", "/admin/fares/{rule_id}/activate"): "admin.fares.activate",
    ("GET", "/admin/fares/versions"): "admin.fares.read",
    ("GET", "/admin/fare-drafts"): "admin.fares.read",
    ("POST", "/admin/fare-drafts"): "admin.fares.draft",
    ("POST", "/admin/fare-drafts/{rule_id}/approve"): "admin.fares.approve",
    ("POST", "/admin/fare-drafts/{rule_id}/activate"): "admin.fares.activate",
    ("GET", "/admin/vehicle-categories"): "admin.categories.manage",
    ("POST", "/admin/vehicle-categories"): "admin.categories.manage",
    ("PUT", "/admin/vehicle-categories/{category_id}"): "admin.categories.manage",
    ("POST", "/vehicles/categories"): "admin.categories.manage",
    ("PUT", "/vehicles/categories/{category_id}"): "admin.categories.manage",
    ("DELETE", "/vehicles/categories/{category_id}"): "admin.categories.manage",
    ("GET", "/admin/operating-cities"): "admin.governance.manage",
    ("POST", "/admin/operating-cities"): "admin.governance.manage",
    ("PATCH", "/admin/operating-cities/{city_id}"): "admin.governance.manage",
    ("GET", "/location/admin/places"): "admin.zones.manage",
    ("POST", "/location/admin/places"): "admin.zones.manage",
    ("POST", "/location/admin/places/seed"): "admin.zones.manage",
    ("DELETE", "/location/admin/places/{place_id}"): "admin.zones.manage",
    ("GET", "/admin/geofences"): "admin.zones.manage",
    ("GET", "/admin/geofences/export"): "admin.geofences.manage",
    ("POST", "/admin/geofences/import"): "admin.geofences.manage",
    ("GET", "/admin/geofences/audit"): "admin.zones.manage",
    ("POST", "/admin/geofences"): "admin.geofences.manage",
    ("POST", "/admin/geofences/preview"): "admin.geofences.manage",
    ("POST", "/admin/geofences/{zone_id}/submit"): "admin.geofences.manage",
    ("POST", "/admin/geofences/{zone_id}/approve"): "admin.geofences.manage",
    ("POST", "/admin/geofences/{zone_id}/activate"): "admin.geofences.manage",
    ("PUT", "/admin/geofences/{zone_id}"): "admin.geofences.manage",
    ("DELETE", "/admin/geofences/{zone_id}"): "admin.geofences.manage",
    ("GET", "/admin/calendar"): "admin.calendar.manage",
    ("POST", "/admin/calendar"): "admin.calendar.manage",
    ("DELETE", "/admin/calendar/{event_id}"): "admin.calendar.manage",
    ("POST", "/admin/surge/preview"): "admin.surge.manage",
    ("POST", "/admin/surge/rules"): "admin.surge.manage",
    ("GET", "/admin/surge/rules"): "admin.surge.manage",
    ("GET", "/admin/records/{subject_type}/{subject_id}/notes"): "admin.notes.manage",
    ("POST", "/admin/records/{subject_type}/{subject_id}/notes"): "admin.notes.manage",
    ("GET", "/admin/financeops/payouts"): "admin.finance.payouts.read",
    ("GET", "/admin/financeops/payouts/reconciliation"): "admin.finance.payouts.read",
    ("POST", "/admin/financeops/payouts/{payout_id}/investigate"): "admin.finance.payouts.approve",
    ("POST", "/admin/financeops/payouts/{payout_id}/approve"): "admin.finance.payouts.approve",
    ("GET", "/admin/commissions"): "admin.finance.commissions.review",
    ("GET", "/admin/commissions/access"): "admin.finance.commissions.review",
    ("GET", "/admin/commissions/reviewers"): "admin.finance.commissions.manage",
    ("PUT", "/admin/commissions/reviewers/{user_id}"): "admin.finance.commissions.manage",
    ("POST", "/admin/commissions"): "admin.finance.commissions.manage",
    ("GET", "/admin/broadcasts"): "admin.broadcasts.manage",
    ("POST", "/admin/broadcasts"): "admin.broadcasts.manage",
    ("GET", "/admin/refunds"): "admin.finance.refunds.read",
    ("GET", "/admin/support/tickets"): "admin.support.manage",
    ("GET", "/admin/support/tickets/{ticket_id}"): "admin.support.manage",
    ("POST", "/admin/support/tickets/{ticket_id}/messages"): "admin.support.manage",
    ("POST", "/admin/support/tickets/{ticket_id}/read"): "admin.support.manage",
    ("GET", "/admin/support/legacy-driver-tickets"): "admin.support.manage",
    ("POST", "/admin/support/legacy-driver-tickets/{ticket_id}/reply"): "admin.support.manage",
    ("PUT", "/admin/support/tickets/{ticket_id}/status"): "admin.support.manage",
    ("POST", "/admin/support/tickets/{ticket_id}/internal-note"): "admin.support.collaborate",
    ("GET", "/driver-onboarding/admin/tickets"): "admin.support.manage",
    ("PATCH", "/driver-onboarding/admin/tickets/{ticket_id}"): "admin.support.manage",
    ("POST", "/admin/financeops/commission-impact"): "admin.finance.commissions.manage",
    ("GET", "/admin/financeops/commissions"): "admin.finance.commissions.manage",
    ("POST", "/admin/financeops/commissions"): "admin.finance.commissions.manage",
    ("POST", "/admin/financeops/commissions/{rule_id}/review"): "admin.finance.commissions.manage",
    ("GET", "/admin/payouts"): "admin.finance.payouts.read",
    ("POST", "/admin/payouts/{payout_id}/approve"): "admin.finance.payouts.approve",
    ("POST", "/admin/payouts/{payout_id}/reject"): "admin.finance.payouts.approve",
    ("POST", "/admin/payouts/{payout_id}/settle"): "admin.finance.payouts.approve",
    ("GET", "/admin/financeops/refunds"): "admin.finance.refunds.read",
    ("POST", "/admin/financeops/refunds"): "admin.finance.refunds.approve",
    ("POST", "/admin/financeops/refunds/{refund_id}/review"): "admin.finance.refunds.approve",
    ("GET", "/admin/financeops/payment-exceptions"): "admin.finance.refunds.read",
    ("GET", "/admin/financeops/webhooks"): "admin.finance.webhooks.replay",
    ("POST", "/admin/financeops/webhooks/{inbox_id}/replay"): "admin.finance.webhooks.replay",
    ("GET", "/admin/financeops/wallet-adjustments"): "admin.finance.wallet.read",
    ("POST", "/admin/financeops/wallet-adjustments"): "admin.finance.wallet.request",
    ("POST", "/admin/financeops/wallet-adjustments/{request_id}/approve"): "admin.finance.wallet.approve",
    ("GET", "/admin/financeops/ledger.csv"): "admin.finance.ledger.export",
    ("GET", "/admin/financeops/invoice-corrections"): "admin.finance.invoices.correct",
    ("POST", "/admin/financeops/invoice-corrections"): "admin.finance.invoices.correct",
    ("POST", "/admin/financeops/invoice-corrections/{request_id}/review"): "admin.finance.invoices.correct",
    ("GET", "/admin/supportops/tickets"): "admin.support.manage",
    ("GET", "/admin/supportops/workload"): "admin.support.manage",
    ("POST", "/admin/supportops/tickets/{ticket_id}/assign"): "admin.support.manage",
    ("GET", "/admin/supportops/tickets/{ticket_id}/internal-notes"): "admin.support.collaborate",
    ("POST", "/admin/supportops/tickets/{ticket_id}/internal-notes"): "admin.support.collaborate",
    ("POST", "/admin/supportops/tickets/{ticket_id}/templates/{template_id}/send"): "admin.support.manage",
    ("GET", "/admin/supportops/templates"): "admin.support.templates.manage",
    ("POST", "/admin/supportops/templates"): "admin.support.templates.manage",
    ("GET", "/admin/supportops/escalation-policies"): "admin.support.policies.manage",
    ("POST", "/admin/supportops/escalation-policies"): "admin.support.policies.manage",
    ("POST", "/admin/supportops/tickets/{ticket_id}/escalate"): "admin.support.manage",
    ("POST", "/admin/communications/preview"): "admin.broadcasts.manage",
    ("GET", "/admin/communications/broadcasts"): "admin.broadcasts.manage",
    ("POST", "/admin/communications/broadcasts"): "admin.broadcasts.manage",
    ("GET", "/admin/communications/opt-outs"): "admin.broadcasts.optout.read",
    ("GET", "/admin/notification-ops/dashboard"): "admin.notifications.read",
    ("GET", "/admin/notification-ops/consent-audit"): "admin.notifications.read",
    ("GET", "/admin/notification-ops/templates"): "admin.notifications.templates.manage",
    ("PUT", "/admin/notification-ops/templates"): "admin.notifications.templates.manage",
    ("POST", "/admin/notification-ops/templates/{template_key}/preview"): "admin.notifications.templates.manage",
    ("POST", "/admin/notification-ops/notifications/{notification_id}/replay"): "admin.notifications.replay",
    ("GET", "/admin/analytics/funnel"): "admin.analytics.read",
    ("GET", "/admin/analytics/cancellations"): "admin.analytics.read",
    ("GET", "/admin/analytics/driver-acceptance"): "admin.analytics.read",
    ("GET", "/admin/analytics/driver-utilization"): "admin.analytics.read",
    ("GET", "/admin/analytics/eta-accuracy"): "admin.analytics.read",
    ("GET", "/admin/analytics/fare-accuracy"): "admin.analytics.read",
    ("GET", "/admin/analytics/zone-demand-forecast"): "admin.analytics.read",
    ("GET", "/admin/analytics/zone-supply-forecast"): "admin.analytics.read",
    ("GET", "/admin/analytics/shared-rides"): "admin.analytics.read",
    ("GET", "/admin/location-ops/quality"): "admin.analytics.read",
    ("GET", "/admin/location-ops/provider-health"): "admin.analytics.read",
    ("GET", "/admin/location-ops/driver-density"): "admin.analytics.read",
    ("GET", "/admin/location-ops/spoof-signals"): "admin.analytics.read",
    ("GET", "/admin/location-ops/retention-controls"): "admin.governance.retention",
    ("PUT", "/admin/location-ops/retention-controls"): "admin.governance.retention",
    ("POST", "/admin/location-ops/retention-purge"): "admin.governance.retention",
    ("GET", "/admin/location-ops/road-restrictions"): "admin.analytics.read",
    ("POST", "/admin/location-ops/road-restrictions"): "admin.governance.manage",
    ("GET", "/admin/heat-map/monitor"): "admin.analytics.read",
    ("GET", "/admin/analytics/customer-cohorts"): "admin.analytics.read",
    ("GET", "/admin/analytics/driver-cohorts"): "admin.analytics.read",
    ("GET", "/admin/analytics/promo-effectiveness"): "admin.analytics.read",
    ("GET", "/admin/analytics/referral-fraud"): "admin.analytics.read",
    ("GET", "/admin/analytics/payment-success"): "admin.analytics.read",
    ("GET", "/admin/analytics/refunds"): "admin.analytics.read",
    ("GET", "/admin/analytics/support-sla"): "admin.analytics.read",
    ("GET", "/admin/analytics/safety-trends"): "admin.analytics.read",
    ("POST", "/admin/analytics/export"): "admin.reports.export",
    ("GET", "/admin/reports/scheduled"): "admin.reports.manage",
    ("POST", "/admin/reports/scheduled"): "admin.reports.manage",
    ("GET", "/admin/reports/custom"): "admin.reports.manage",
    ("POST", "/admin/reports/custom"): "admin.reports.manage",
    ("POST", "/admin/reports/custom/{config_id}/execute"): "admin.reports.manage",
    ("GET", "/admin/governance/audit-logs"): "admin.audit.read",
    ("POST", "/admin/governance/justify-action"): "admin.governance.justify",
    ("GET", "/admin/governance/sensitive-access"): "admin.governance.audit",
    ("POST", "/admin/governance/sensitive-access"): "admin.governance.audit",
    ("GET", "/admin/governance/retention-policies"): "admin.governance.retention",
    ("PUT", "/admin/governance/retention-policies/{category}"): "admin.governance.retention",
    ("POST", "/admin/governance/retention-policies/{category}/purge"): "admin.governance.retention",
    ("GET", "/admin/privacy/dsar-requests"): "admin.privacy.manage",
    ("POST", "/admin/privacy/dsar-requests/{request_id}/review"): "admin.privacy.manage",
    ("GET", "/admin/payments"): "admin.finance.refunds.read",
    ("POST", "/admin/payments/{payment_id}/refund"): "admin.finance.refunds.approve",
    ("GET", "/admin/refund-requests"): "admin.finance.refunds.read",
    ("POST", "/admin/refunds/{refund_id}/review"): "admin.finance.refunds.approve",
    ("GET", "/admin/webhooks"): "admin.finance.webhooks.replay",
    ("POST", "/admin/webhooks/{inbox_id}/replay"): "admin.finance.webhooks.replay",
    ("GET", "/admin/reconciliation/anomalies"): "admin.finance.refunds.read",
    ("POST", "/admin/reconciliation/anomalies/{anomaly_id}/resolve"): "admin.finance.refunds.approve",
    ("POST", "/admin/reconciliation/run"): "admin.finance.refunds.approve",
    ("GET", "/admin/live-feed"): "admin.rides.read",
    ("GET", "/admin/dashboard/stats"): "admin.analytics.read",
    ("GET", "/admin/driver-earnings"): "admin.finance.payouts.read",
    ("GET", "/admin/audit-logs"): "admin.audit.read",
    ("GET", "/admin/permissions"): "admin.roles.manage",
    ("GET", "/admin/reports"): "admin.reports.manage",
    ("GET", "/admin/shared-rides/analytics"): "admin.analytics.read",
    ("GET", "/admin/backups"): "admin.backups.manage",
    ("POST", "/admin/backups/trigger"): "admin.backups.manage",
    ("GET", "/admin/audio-recordings"): "admin.safety.audio.read",
    ("GET", "/admin/audio-recordings/{session_id}"): "admin.safety.audio.read",
    ("POST", "/admin/audio-recordings/{session_id}/playback"): "admin.safety.audio.playback",
    ("POST", "/admin/audio-recordings/purge"): "admin.governance.retention",
    ("GET", "/admin/disputes"): "admin.support.manage",
    ("POST", "/admin/disputes/{dispute_id}/resolve"): "admin.support.manage",
    ("POST", "/admin/commissions/{rule_id}/review"): "admin.finance.commissions.review",
    ("GET", "/admin/corporate-billings"): "admin.corporate.read",
    ("GET", "/admin/corporate/accounts"): "admin.corporate.read",
    ("GET", "/admin/corporate/accounts/{account_id}"): "admin.corporate.read",
    ("POST", "/admin/corporate/accounts/{account_id}/approve"): "admin.corporate.manage",
    ("POST", "/admin/corporate/accounts/{account_id}/reject"): "admin.corporate.manage",
    ("POST", "/admin/corporate/accounts/{account_id}/suspend"): "admin.corporate.manage",
    ("POST", "/admin/corporate/accounts/{account_id}/reactivate"): "admin.corporate.manage",
    ("POST", "/admin/corporate/invoices/generate"): "admin.corporate.manage",
    ("GET", "/admin/customer-kyc/documents"): "admin.customers.kyc.read",
    ("GET", "/admin/customer-kyc/documents/{document_id}/download"): "admin.customers.kyc.read",
    ("POST", "/admin/customer-kyc/documents/{document_id}/review"): "admin.customers.kyc.review",
    ("GET", "/admin/customers/{customer_id}/wallet"): "admin.finance.wallet.read",
    ("GET", "/admin/customers/{customer_id}/wallet/transactions"): "admin.finance.wallet.read",
    ("POST", "/wallets/admin/compensate"): "admin.finance.wallet.approve",
    ("PUT", "/admin/drivers/{driver_id}/duty"): "admin.drivers.approve",
    ("GET", "/admin/drivers/{driver_id}/service-areas"): "admin.drivers.read",
    ("PUT", "/admin/drivers/{driver_id}/service-areas/{service_area_id}"): "admin.drivers.approve",
    ("DELETE", "/admin/drivers/{driver_id}/service-areas/{service_area_id}"): "admin.drivers.approve",
    ("GET", "/admin/service-area-requests"): "admin.drivers.read",
    ("POST", "/admin/service-area-requests/{request_id}/approve"): "admin.drivers.approve",
    ("POST", "/admin/service-area-requests/{request_id}/reject"): "admin.drivers.approve",
    ("GET", "/admin/service-area-corridors"): "admin.zones.manage",
    ("POST", "/admin/service-area-corridors"): "admin.zones.manage",
    ("PATCH", "/admin/service-area-corridors/{corridor_id}"): "admin.zones.manage",
    ("DELETE", "/admin/service-area-corridors/{corridor_id}"): "admin.zones.manage",
    ("GET", "/admin/service-areas/coverage-monitor"): "admin.drivers.read",
    ("GET", "/admin/fleet/stats"): "admin.fleet.read",
    ("GET", "/admin/fleet/vehicles"): "admin.fleet.read",
    ("POST", "/admin/fleet/vehicles"): "admin.fleet.manage",
    ("PATCH", "/admin/fleet/vehicles/{vehicle_id}"): "admin.fleet.manage",
    ("DELETE", "/admin/fleet/vehicles/{vehicle_id}"): "admin.fleet.manage",
    ("POST", "/admin/fleet/vehicles/{vehicle_id}/assign"): "admin.fleet.manage",
    ("POST", "/admin/fleet/vehicles/{vehicle_id}/unassign"): "admin.fleet.manage",
    ("POST", "/admin/geofences/verify-point"): "admin.zones.manage",
    ("POST", "/location/geofences"): "admin.geofences.manage",
    ("POST", "/location/road-restrictions"): "admin.governance.manage",
    ("DELETE", "/location/road-restrictions/{restriction_id}"): "admin.governance.manage",
    ("GET", "/location/admin/fleet-map"): "admin.rides.read",
    ("GET", "/admin/payout-accounts"): "admin.finance.payouts.read",
    ("POST", "/admin/payout-accounts/{account_id}/verify"): "admin.finance.payouts.approve",
    ("POST", "/admin/payout-accounts/{account_id}/reject"): "admin.finance.payouts.approve",
    ("POST", "/admin/payouts/{payout_id}/execute"): "admin.finance.payouts.approve",
    ("POST", "/admin/payouts/{payout_id}/manual-transfer"): "admin.finance.payouts.approve",
    ("POST", "/admin/payouts/{payout_id}/confirm-manual-transfer"): "admin.finance.payouts.approve",
    ("POST", "/admin/payouts/{payout_id}/reconcile"): "admin.finance.payouts.approve",
    ("POST", "/admin/payouts/{payout_id}/retry"): "admin.finance.payouts.approve",
    ("POST", "/admin/payouts/{payout_id}/fail"): "admin.finance.payouts.approve",
    ("GET", "/admin/promos"): "admin.promos.manage",
    ("POST", "/admin/promos"): "admin.promos.manage",
    ("DELETE", "/admin/promos/{promo_id}"): "admin.promos.manage",
    ("POST", "/admin/passes"): "admin.promos.manage",
    ("GET", "/driver-onboarding/admin/tickets"): "admin.drivers.read",
    ("PATCH", "/driver-onboarding/admin/tickets/{ticket_id}"): "admin.drivers.approve",
    ("GET", "/drivers/financials/admin/summary"): "admin.finance.payouts.read",
    ("GET", "/drivers/financials/admin/reconciliations"): "admin.finance.payouts.read",
    ("POST", "/drivers/financials/admin/reconciliations/{reconciliation_id}/retry"): "admin.finance.payouts.approve",
    ("GET", "/drivers/financials/admin/support-requests"): "admin.finance.payouts.read",
    ("POST", "/drivers/financials/admin/support-requests/{request_id}/review"): "admin.finance.payouts.approve",
    ("GET", "/drivers/vehicle-inspections/admin/driver/{driver_id}"): "admin.drivers.documents",
    ("PUT", "/drivers/vehicle-inspections/admin/{inspection_id}/review"): "admin.drivers.approve",
    ("GET", "/gift-cards/admin/overview"): "admin.promos.manage",
    ("POST", "/gift-cards/admin/{gift_card_id}/cancel"): "admin.promos.manage",
    ("GET", "/loyalty-feedback/admin/referrals/fraud-queue"): "admin.promos.manage",
    ("POST", "/loyalty-feedback/admin/referrals/{referral_id}/review"): "admin.promos.manage",
    ("GET", "/loyalty-feedback/admin/service-recovery/history"): "admin.support.manage",
    ("POST", "/loyalty-feedback/admin/service-recovery"): "admin.support.manage",
    ("GET", "/safety/admin/cases"): "admin.safety.cases.read",
    ("POST", "/safety/admin/cases/{ticket_number}/resolve"): "admin.safety.cases.resolve",
}


async def get_current_admin(
    user: User = Depends(require_role("admin")),
    request: Request = None,
    db: AsyncSession = Depends(get_db),
) -> User:
    auth = request.headers.get("authorization", "") if request else ""
    token = auth.removeprefix("Bearer ")
    try:
        claims = decode_jwt_token(token)
        session_id = claims.get("session_id")
    except Exception:
        session_id = None
    verified_session = await db.get(Session, session_id) if session_id else None
    is_test_bypass = (
        os.getenv("TESTING") == "1"
        and settings.ENVIRONMENT != "production"
        and verified_session is not None
        and verified_session.user_id == user.id
    )
    if not user.mfa_enabled or not verified_session or verified_session.user_id != user.id or not verified_session.mfa_verified:
        if not is_test_bypass:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Complete administrator MFA sign-in before using this console.",
                headers={"WWW-Authenticate": "Bearer"},
            )

    assigned = (await db.execute(select(AdminUserRole.role_id).where(AdminUserRole.user_id == user.id))).scalars().all()
    if not assigned:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Administrator role assignment is required before console access.")

    role_rows = (await db.execute(select(AdminRole).where(AdminRole.id.in_(assigned)))).scalars().all()
    # A provisioned Super Administrator has global console access, but still must
    # satisfy the active-session and MFA checks above.
    if any(role.is_superuser for role in role_rows):
        return user

    route = request.scope.get("route") if request else None
    route_path = getattr(route, "path", "")
    api_prefix = "/api/v1"
    normalized_path = route_path[len(api_prefix):] if route_path.startswith(api_prefix) else route_path
    needed = _ADMIN_PERMISSION_PATHS.get((request.method.upper(), normalized_path)) if request else None
    if not needed:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Administrator route is not registered in RBAC policy.")
    permission = (await db.execute(
        select(AdminPermission.id)
        .join(AdminRolePermission, AdminRolePermission.permission_id == AdminPermission.id)
        .where(AdminRolePermission.role_id.in_(assigned), AdminPermission.permission_key == needed)
        .limit(1)
    )).first()
    if not permission:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Administrator permission required: {needed}.")
    return user


async def get_current_super_admin(
    user: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Require a provisioned Super Administrator role after normal MFA/session validation."""
    has_super_role = (
        await db.execute(
            select(AdminRole.id)
            .join(AdminUserRole, AdminUserRole.role_id == AdminRole.id)
            .where(AdminUserRole.user_id == user.id, AdminRole.is_superuser.is_(True))
            .limit(1)
        )
    ).scalar_one_or_none()
    if not has_super_role:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Super Administrator access is required to configure platform commission rates.",
        )
    return user


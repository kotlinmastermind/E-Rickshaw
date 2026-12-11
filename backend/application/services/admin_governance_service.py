"""Audited, permission-scoped administrator workflows."""
import json
import math
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy import and_, delete, desc, func, or_, select, case, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import settings
from backend.domain.models import (
    AdminCalendarEvent, AdminPermission, AdminRecordNote, AdminReviewTemplate,
    AdminRole, AdminRolePermission, AdminUserRole, AdministrativeAuditLog, AuditLog,
    DriverDocument, DriverProfile, FareRule, GeofenceZone, MultiCityOperatingConfig, PooledTrip, Ride, RideAssignment,
    RideStatusEvent, Session, User, VehicleCategory, GeofenceZoneAudit,
)
from backend.domain.state_machine.ride_state_machine import ACTIVE_RIDE_STATUSES

from backend.application.services.geofence_geometry import (
    geometries_overlap,
    geometry_to_geojson,
    parse_stored_geometry,
    validate_boundary_input,
    MAX_STORED_BOUNDARY_VERTICES,
)



class AdminGovernanceService:
    def __init__(self, db: AsyncSession):
        self.db = db

    def audit(self, admin_id: str, action: str, resource: str, target_id: Optional[str], data: Dict[str, Any]) -> None:
        self.db.add(AuditLog(
            actor_id=admin_id,
            actor_role="admin",
            action=action,
            target_resource=resource,
            target_id=target_id,
            status="SUCCESS",
            metadata_json=json.dumps(data, ensure_ascii=False)
        ))

    async def list_users(self, search: str = "", role: str = "", active: Optional[bool] = None, page: int = 1, limit: int = 50) -> Dict[str, Any]:
        stmt = select(User)
        if role in {"customer", "driver", "admin"}:
            stmt = stmt.where(User.role == role)
        if active is not None:
            stmt = stmt.where(User.is_active == active)
        query = search.strip()
        if query:
            term = f"%{query}%"
            stmt = stmt.where(or_(User.full_name.ilike(term), User.email.ilike(term), User.phone_number.ilike(term), User.id.ilike(term)))
        count = int((await self.db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one())
        users = (await self.db.execute(stmt.order_by(desc(User.created_at)).offset((page - 1) * limit).limit(limit))).scalars().all()
        return {"users": [{"id": u.id, "full_name": u.full_name, "email": u.email, "phone_number": u.phone_number,
                            "role": u.role, "is_active": u.is_active, "mfa_enabled": u.mfa_enabled,
                            "email_verified": u.email_verified, "created_at": u.created_at.isoformat()} for u in users],
                "page": page, "limit": limit, "total": count}

    async def set_customer_status(self, admin_id: str, user_id: str, is_active: bool, reason: str) -> Dict[str, Any]:
        user = await self.db.get(User, user_id)
        if not user or user.role.lower() != "customer":
            raise HTTPException(404, "Customer account not found.")
        if len(reason.strip()) < 10:
            raise HTTPException(422, "Provide an audit reason of at least 10 characters.")
        user.is_active = is_active
        self.audit(admin_id, "CUSTOMER_REINSTATED" if is_active else "CUSTOMER_SUSPENDED", "users", user.id,
                   {"is_active": is_active, "reason": reason.strip()})
        await self.db.commit()
        return {"user_id": user.id, "is_active": user.is_active, "status": "ACTIVE" if is_active else "SUSPENDED"}

    async def bulk_customer_status(self, admin_id: str, user_ids: List[str], is_active: bool, reason: str) -> Dict[str, Any]:
        if not 1 <= len(set(user_ids)) <= 50 or len(set(user_ids)) != len(user_ids):
            raise HTTPException(422, "Choose 1 to 50 distinct customer records.")
        if len(reason.strip()) < 10:
            raise HTTPException(422, "Provide an audit reason of at least 10 characters.")
        users = (await self.db.execute(select(User).where(User.id.in_(user_ids)).with_for_update())).scalars().all()
        by_id = {u.id: u for u in users}
        changed, skipped = [], []
        for user_id in user_ids:
            user = by_id.get(user_id)
            if not user or user.role.lower() != "customer":
                skipped.append({"user_id": user_id, "reason": "Not a customer account."})
                continue
            user.is_active = is_active
            self.audit(admin_id, "CUSTOMER_BULK_REINSTATED" if is_active else "CUSTOMER_BULK_SUSPENDED", "users", user.id,
                       {"is_active": is_active, "reason": reason.strip(), "bulk": True})
            changed.append(user.id)
        await self.db.commit()
        return {"changed_ids": changed, "skipped": skipped, "changed_count": len(changed), "skipped_count": len(skipped)}

    async def list_drivers(
        self,
        approval_status: str = "",
        state_code: str = "",
        city: str = "",
        locality: str = "",
        service_area_id: str = "",
    ) -> List[Dict[str, Any]]:
        from backend.domain.models import DriverServiceAreaAssignment

        status_canonical_map = {
            "APPROVED": "APPROVED",
            "APPROVE": "APPROVED",
            "YES": "APPROVED",
            "TRUE": "APPROVED",
            "1": "APPROVED",
            "REJECTED": "REJECTED",
            "REJECT": "REJECTED",
            "NO": "REJECTED",
            "SUSPENDED": "SUSPENDED",
            "PENDING": "PENDING"
        }
        stmt = select(DriverProfile, User).join(User, User.id == DriverProfile.user_id)
        if approval_status:
            normalized_filter = status_canonical_map.get(approval_status.strip().upper(), approval_status.strip().upper())
            variants = [k for k, v in status_canonical_map.items() if v == normalized_filter] or [normalized_filter]
            stmt = stmt.where(or_(DriverProfile.approval_status.in_(variants), func.upper(DriverProfile.approval_status).in_(variants)))
        if state_code and state_code.strip():
            stmt = stmt.where(func.upper(DriverProfile.state_code) == state_code.strip().upper())
        if city and city.strip():
            stmt = stmt.where(func.lower(DriverProfile.city_name).contains(city.strip().lower()))
        if locality and locality.strip():
            stmt = stmt.where(func.lower(DriverProfile.locality_name).contains(locality.strip().lower()))
        if service_area_id and service_area_id.strip():
            stmt = stmt.join(
                DriverServiceAreaAssignment,
                (DriverServiceAreaAssignment.driver_id == DriverProfile.id)
                & (DriverServiceAreaAssignment.service_area_id == service_area_id.strip())
                & DriverServiceAreaAssignment.is_active.is_(True),
            )

        rows = (await self.db.execute(stmt.order_by(DriverProfile.created_at.asc()))).all()

        # Batch-aggregate document counts & active area assignments to eliminate N+1 loops
        doc_stats_stmt = (
            select(
                DriverDocument.driver_id,
                func.count(DriverDocument.id).label("total"),
                func.sum(case((DriverDocument.verification_status == "PENDING", 1), else_=0)).label("pending")
            )
            .group_by(DriverDocument.driver_id)
        )
        doc_stats_rows = (await self.db.execute(doc_stats_stmt)).all()
        doc_stats = {r.driver_id: (int(r.total or 0), int(r.pending or 0)) for r in doc_stats_rows}

        area_rows = (await self.db.execute(
            select(DriverServiceAreaAssignment.driver_id, DriverServiceAreaAssignment.service_area_id)
            .where(DriverServiceAreaAssignment.is_active.is_(True))
        )).all()
        driver_areas_map: Dict[str, List[str]] = {}
        for d_id, sa_id in area_rows:
            driver_areas_map.setdefault(d_id, []).append(sa_id)

        result = []
        for driver, user in rows:
            count, pending = doc_stats.get(driver.id, (0, 0))
            raw_st = str(driver.approval_status or "PENDING").strip().upper()
            canonical_status = status_canonical_map.get(raw_st, "PENDING")
            result.append({"id": driver.id, "user_id": user.id, "full_name": user.full_name, "email": user.email,
                           "phone_number": user.phone_number,
                           "license_number": driver.license_number, "approval_status": canonical_status,
                           "state_code": getattr(driver, "state_code", None),
                           "state_name": getattr(driver, "state_name", None),
                           "city_name": getattr(driver, "city_name", None),
                           "locality_name": getattr(driver, "locality_name", None),
                           "postal_code": getattr(driver, "postal_code", None),
                           "assigned_service_area_ids": driver_areas_map.get(driver.id, []),
                           "rating_average": driver.rating_average, "total_trips": driver.total_trips,
                           "documents_count": count, "pending_documents": pending})
        return result

    async def get_driver_safety_review(self, driver_id: str) -> Dict[str, Any]:
        driver = await self.db.get(DriverProfile, driver_id)
        if not driver:
            raise HTTPException(404, "Driver record not found.")
        from backend.application.services.driver_safety_gate import (
            IDENTITY_PROVIDER_CONFIGURED,
            BACKGROUND_PROVIDER_CONFIGURED,
            get_current_manual_verification_records,
        )
        from backend.domain.models import DriverSafetyVerification
        manual = await get_current_manual_verification_records(self.db, driver_id)
        current = (await self.db.execute(
            select(DriverSafetyVerification)
            .where(DriverSafetyVerification.driver_id == driver_id, DriverSafetyVerification.is_current.is_(True))
            .order_by(desc(DriverSafetyVerification.created_at))
        )).scalars().all()
        by_type = {row.verification_type: row for row in current}
        identity_verified = bool(
            (IDENTITY_PROVIDER_CONFIGURED and driver.identity_verified and not driver.identity_reverification_due)
            or (not driver.identity_reverification_due and "IDENTITY" in manual)
        )
        background_verified = bool(
            (BACKGROUND_PROVIDER_CONFIGURED and str(driver.background_check_status or "").upper() in {"VERIFIED", "VERIFIED_POLICE_CLEARED"})
            or "BACKGROUND" in manual
        )
        safety_eligible = bool(identity_verified and background_verified)

        def as_utc(value: Optional[datetime]) -> Optional[datetime]:
            if value is None:
                return None
            return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)

        async def summary(kind: str, verified: bool) -> Dict[str, Any]:
            row = by_type.get(kind)
            effective_status = "VERIFIED" if verified else (row.status if row else "NOT_SUBMITTED")
            now = datetime.now(timezone.utc)
            if row and row.is_current and kind == "BACKGROUND" and as_utc(row.evidence_issued_at) > now - timedelta(days=7):
                effective_status = "WAITING_7_DAY_HOLD"
            elif row and row.status == "VERIFIED" and not verified:
                from backend.domain.models import DriverDocument
                source_document = await self.db.get(DriverDocument, row.evidence_document_id)
                if (row.expires_at and as_utc(row.expires_at) <= now) or (
                    source_document and source_document.expires_at and as_utc(source_document.expires_at) <= now
                ):
                    effective_status = "EXPIRED"
                elif kind == "IDENTITY":
                    effective_status = "REVERIFICATION_REQUIRED"
                else:
                    effective_status = "SOURCE_DOCUMENT_NOT_VALID"
            return {
                "status": effective_status,
                "verification_id": row.id if row else None,
                "verification_method": row.verification_method if row else None,
                "evidence_document_id": row.evidence_document_id if row else None,
                "issuing_authority": row.issuing_authority if row else None,
                "submitted_by": row.submitted_by if row else None,
                "reviewed_by": row.reviewed_by if row else None,
                "reviewed_at": row.reviewed_at.isoformat() if row and row.reviewed_at else None,
                "is_current": bool(row and row.is_current),
            }
        identity_summary = await summary("IDENTITY", identity_verified)
        background_summary = await summary("BACKGROUND", background_verified)
        return {
            "driver_id": driver.id,
            "approval_status": str(driver.approval_status or "PENDING").upper(),
            "identity_status": identity_summary["status"],
            "identity_verified": identity_verified,
            "identity_provider_configured": IDENTITY_PROVIDER_CONFIGURED,
            "background_check_status": "VERIFIED_POLICE_CLEARED" if background_verified else background_summary["status"],
            "background_verified": background_verified,
            "background_provider_configured": BACKGROUND_PROVIDER_CONFIGURED,
            "manual_verification_available": True,
            "manual_identity": identity_summary,
            "manual_background": background_summary,
            "safety_eligible": safety_eligible,
            "safety_block_reason": None if safety_eligible else (
                "Identity and police-clearance evidence must be independently reviewed by two different Admins. "
                "Police clearance must be at least 7 days old and current."
            ),
        }

    async def list_driver_documents(self, driver_id: str) -> List[Dict[str, Any]]:
        if not await self.db.get(DriverProfile, driver_id):
            raise HTTPException(404, "Driver record not found.")
        docs = (await self.db.execute(select(DriverDocument).where(DriverDocument.driver_id == driver_id).order_by(desc(DriverDocument.created_at)))).scalars().all()
        return [{"id": d.id, "document_type": d.document_type, "file_name": d.file_name, "mime_type": d.mime_type,
                 "file_size_bytes": d.file_size_bytes, "verification_status": d.verification_status,
                 "rejection_reason": d.rejection_reason, "expires_at": d.expires_at.isoformat() if d.expires_at else None,
                 "uploaded_at": d.created_at.isoformat()} for d in docs]

    async def driver_document_path(self, document_id: str) -> tuple[Path, str, str]:
        document = await self.db.get(DriverDocument, document_id)
        if not document:
            raise HTTPException(404, "Driver document not found.")
        root = Path(settings.STORAGE_LOCAL_DIR).resolve()
        path = Path(document.storage_path).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise HTTPException(404, "Private document content is not available from this storage provider.")
        return path, document.mime_type, Path(document.file_name).name

    async def driver_document_content(self, document_id: str) -> tuple[bytes, str, str]:
        document = await self.db.get(DriverDocument, document_id)
        if not document:
            raise HTTPException(404, "Driver document not found.")
        root = Path(settings.STORAGE_LOCAL_DIR).resolve()
        if document.storage_path and not str(document.storage_path).startswith("private://"):
            path = Path(document.storage_path).resolve()
            if path.is_relative_to(root) and path.is_file():
                return path.read_bytes(), document.mime_type or "application/octet-stream", Path(document.file_name).name
        from backend.integrations.storage.provider import get_storage_provider
        content = await get_storage_provider().get_document_bytes(document.storage_path or "")
        if not content:
            raise HTTPException(404, "Private document content is not available from this storage provider.")
        return content, document.mime_type or "application/octet-stream", Path(document.file_name).name

    async def has_supervisor_authority(self, admin_id: str) -> tuple[bool, str]:
        """
        Server-side verification of supervisory authority for sensitive operational reversals.
        Returns (is_authorized, authorization_context).
        Authorized if admin holds a role with is_superuser=True or the specific
        domain supervisory permission 'admin.drivers.approve'.
        """
        assigned = (
            await self.db.execute(
                select(AdminUserRole.role_id).where(AdminUserRole.user_id == admin_id)
            )
        ).scalars().all()
        if not assigned:
            return False, ""

        roles = (
            await self.db.execute(
                select(AdminRole).where(AdminRole.id.in_(assigned))
            )
        ).scalars().all()
        if any(r.is_superuser for r in roles):
            return True, "superuser"

        supervisor_perm = (
            await self.db.execute(
                select(AdminPermission.id)
                .join(AdminRolePermission, AdminRolePermission.permission_id == AdminPermission.id)
                .where(
                    AdminRolePermission.role_id.in_(assigned),
                    AdminPermission.permission_key == "admin.drivers.approve",
                )
                .limit(1)
            )
        ).first()
        if supervisor_perm:
            return True, "admin.drivers.approve"

        return False, ""

    async def review_document(
        self,
        admin_id: str,
        document_id: str,
        status: str,
        reason: str = "",
        driver_id: Optional[str] = None,
        revocation_justification: Optional[str] = None,
    ) -> Dict[str, Any]:
        if driver_id:
            driver = await self.db.get(DriverProfile, driver_id)
            if not driver:
                raise HTTPException(404, "Driver record not found.")

        doc = await self.db.get(DriverDocument, document_id)
        if not doc:
            raise HTTPException(404, "Driver document not found.")

        if driver_id and str(doc.driver_id) != str(driver_id):
            raise HTTPException(400, "Document does not belong to the specified driver.")

        status = status.strip().upper()
        if status not in {"VERIFIED", "REJECTED"}:
            raise HTTPException(422, "Document status must be VERIFIED or REJECTED.")

        previous_status = doc.verification_status
        is_revocation = previous_status == "VERIFIED" and status == "REJECTED"

        if is_revocation:
            rev_just = (revocation_justification or "").strip()
            if not rev_just or len(rev_just) < 8:
                raise HTTPException(
                    422,
                    "Revoking an already verified document requires an explicit revocation justification of at least 8 characters.",
                )

            is_supervisor, auth_context = await self.has_supervisor_authority(admin_id)
            if not is_supervisor:
                raise HTTPException(
                    403,
                    "Supervisor authorization ('admin.drivers.approve' or superuser) is required to revoke a verified document.",
                )

            effective_reason = rev_just
            audit_action = "DRIVER_DOCUMENT_REVOKED"
            authorization_context = auth_context
        elif status == "REJECTED":
            if len(reason.strip()) < 8:
                raise HTTPException(422, "A clear rejection reason of at least 8 characters is required.")
            effective_reason = reason.strip()
            audit_action = "DRIVER_DOCUMENT_REVIEWED"
            authorization_context = "admin.drivers.documents"
        else:
            effective_reason = None
            audit_action = "DRIVER_DOCUMENT_REVIEWED"
            authorization_context = "admin.drivers.documents"

        doc.verification_status = status
        doc.rejection_reason = effective_reason
        doc.reviewed_by = admin_id
        doc.reviewed_at = datetime.now(timezone.utc)

        audit_data = {
            "driver_id": str(doc.driver_id),
            "document_id": str(doc.id),
            "document_type": doc.document_type,
            "previous_status": previous_status,
            "new_status": status,
            "reason": doc.rejection_reason,
            "reviewed_at": doc.reviewed_at.isoformat(),
            "authorization_context": authorization_context,
        }
        if is_revocation:
            audit_data["revocation_justification"] = effective_reason

        try:
            self.audit(
                admin_id,
                audit_action,
                "driver_documents",
                doc.id,
                audit_data,
            )
            await self.db.commit()
            await self.db.refresh(doc)
        except Exception:
            await self.db.rollback()
            raise

        return {
            "document_id": doc.id,
            "driver_id": doc.driver_id,
            "document_type": doc.document_type,
            "verification_status": doc.verification_status,
            "rejection_reason": doc.rejection_reason,
            "reviewed_by": doc.reviewed_by,
            "reviewed_at": doc.reviewed_at.isoformat() if doc.reviewed_at else None,
        }

    async def list_rejection_templates(self) -> List[Dict[str, Any]]:
        rows = (await self.db.execute(select(AdminReviewTemplate).where(AdminReviewTemplate.is_active.is_(True)).order_by(AdminReviewTemplate.title.asc()))).scalars().all()
        return [{"id": r.id, "title": r.title, "reason": r.reason} for r in rows]

    async def create_rejection_template(self, admin_id: str, title: str, reason: str) -> Dict[str, Any]:
        row = AdminReviewTemplate(title=title.strip(), reason=reason.strip(), created_by=admin_id)
        self.db.add(row)
        self.audit(admin_id, "DRIVER_REJECTION_TEMPLATE_CREATED", "admin_review_templates", None, {"title": row.title})
        await self.db.commit()
        await self.db.refresh(row)
        return {"id": row.id, "title": row.title, "reason": row.reason}

    async def list_rides(self, ride_id: str = "", status: str = "", page: int = 1, limit: int = 50) -> Dict[str, Any]:
        stmt = select(Ride)
        if ride_id.strip():
            stmt = stmt.where(Ride.id.ilike(f"%{ride_id.strip()}%"))
        if status:
            stmt = stmt.where(Ride.status == status.upper())
        total = int((await self.db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one())
        rides = (await self.db.execute(stmt.order_by(desc(Ride.requested_at)).offset((page - 1) * limit).limit(limit))).scalars().all()
        return {"rides": [{"id": r.id, "status": r.status, "customer_id": r.customer_id,
                            "assigned_driver_id": r.assigned_driver_id, "pickup_address": r.pickup_address,
                            "destination_address": r.destination_address, "estimated_fare_cents": r.estimated_fare_cents,
                            "final_fare_cents": r.final_fare_cents, "requested_at": r.requested_at.isoformat()} for r in rides],
                "page": page, "limit": limit, "total": total}

    async def ride_timeline(self, ride_id: str) -> Dict[str, Any]:
        ride = await self.db.get(Ride, ride_id)
        if not ride:
            raise HTTPException(404, "Ride not found.")
        events = (await self.db.execute(select(RideStatusEvent).where(RideStatusEvent.ride_id == ride_id).order_by(RideStatusEvent.created_at.asc()))).scalars().all()
        assignments = (await self.db.execute(
            select(RideAssignment)
            .where(RideAssignment.ride_id == ride_id)
            .order_by(RideAssignment.offered_at.asc())
        )).scalars().all()
        return {
            "ride_id": ride.id,
            "status": ride.status,
            "pickup_address": ride.pickup_address,
            "destination_address": ride.destination_address,
            "timeline": [{
                "id": e.id,
                "previous_status": e.previous_status,
                "new_status": e.new_status,
                "trigger_actor": e.trigger_actor,
                "notes": e.notes,
                "metadata": e.metadata_json,
                "created_at": e.created_at.isoformat()
            } for e in events],
            "offer_history": [{
                "assignment_id": assignment.id,
                "driver_id": assignment.driver_id,
                "status": assignment.status,
                "offered_at": assignment.offered_at.isoformat() if assignment.offered_at else None,
                "expires_at": assignment.expires_at.isoformat() if assignment.expires_at else None,
                "responded_at": assignment.responded_at.isoformat() if assignment.responded_at else None,
                "rejection_reason": assignment.rejection_reason,
                "escalation_level": assignment.escalation_level,
                "is_accepted": assignment.is_accepted,
            } for assignment in assignments],
        }

    async def assign_ride(self, admin_id: str, ride_id: str, driver_id: str, reason: str) -> Dict[str, Any]:
        if len(reason.strip()) < 10:
            raise HTTPException(422, "Provide an assignment reason of at least 10 characters.")
        ride = (await self.db.execute(select(Ride).where(Ride.id == ride_id).with_for_update())).scalar_one_or_none()
        driver = await self.db.get(DriverProfile, driver_id)
        if not ride:
            raise HTTPException(404, "Ride not found.")
        if ride.status not in {"REQUESTED", "ASSIGNED"}:
            raise HTTPException(409, "Only requested or assigned rides can be manually assigned.")
        if not driver or driver.approval_status != "APPROVED":
            raise HTTPException(409, "The selected driver is not approved for assignment.")
        user = await self.db.get(User, driver.user_id)
        if not user or not user.is_active:
            raise HTTPException(409, "The selected driver account is inactive.")
        if not ride.service_area_id:
            raise HTTPException(409, "Ride has no validated operational service area.")
        from backend.application.services.service_area_service import ServiceAreaService
        service_areas = ServiceAreaService(self.db)
        resolved_area = await service_areas.resolve_route(
            ride.pickup_latitude, ride.pickup_longitude,
            ride.destination_latitude, ride.destination_longitude,
        )
        if resolved_area.id != ride.service_area_id:
            raise HTTPException(409, "Ride service area no longer matches its route.")
        await service_areas.require_driver_assignment(driver.id, ride.service_area_id)
        await service_areas.require_fresh_driver_inside(driver.id, ride.service_area_id)

        # Re-validate that driver's active vehicle matches the ride's vehicle_category_id
        from backend.domain.models import DriverVehicleAssignment, Vehicle
        stmt_veh = (
            select(Vehicle)
            .join(DriverVehicleAssignment, DriverVehicleAssignment.vehicle_id == Vehicle.id)
            .where(
                DriverVehicleAssignment.driver_id == driver.id,
                DriverVehicleAssignment.is_active.is_(True),
                Vehicle.is_active.is_(True)
            )
        )
        driver_veh = (await self.db.execute(stmt_veh)).scalars().first()
        if not driver_veh or driver_veh.category_id != ride.vehicle_category_id:
            raise HTTPException(409, f"Driver vehicle category mismatch. Expected '{ride.vehicle_category_id}', but driver vehicle is '{driver_veh.category_id if driver_veh else None}'.")

        previous = ride.status
        ride.assigned_driver_id = driver.id
        ride.vehicle_id = driver_veh.id
        ride.status = "ASSIGNED"
        ride.assigned_at = datetime.now(timezone.utc)
        self.db.add(RideAssignment(ride_id=ride.id, driver_id=driver.id, status="ASSIGNED", responded_at=datetime.now(timezone.utc)))
        self.db.add(RideStatusEvent(ride_id=ride.id, previous_status=previous, new_status="ASSIGNED", triggered_by_user_id=admin_id,
                                    trigger_actor="ADMIN", notes=reason.strip(), metadata_json=json.dumps({"driver_id": driver.id, "manual": True})))
        self.audit(admin_id, "RIDE_MANUALLY_ASSIGNED", "rides", ride.id, {"driver_id": driver.id, "reason": reason.strip()})
        await self.db.commit()
        return {"ride_id": ride.id, "assigned_driver_id": driver.id, "status": ride.status}

    async def cancel_ride(self, admin_id: str, ride_id: str, reason: str) -> Dict[str, Any]:
        if len(reason.strip()) < 10:
            raise HTTPException(422, "Provide a cancellation reason of at least 10 characters.")
        ride = (await self.db.execute(select(Ride).where(Ride.id == ride_id).with_for_update())).scalar_one_or_none()
        if not ride:
            raise HTTPException(404, "Ride not found.")
        if ride.status in {"COMPLETED", "CANCELLED", "EXPIRED"}:
            raise HTTPException(409, f"A ride in {ride.status} status cannot be cancelled.")
        previous = ride.status
        ride.status = "CANCELLED"
        ride.cancelled_at = datetime.now(timezone.utc)
        ride.cancellation_reason = reason.strip()
        ride.cancelled_by_role = "admin"
        self.db.add(RideStatusEvent(ride_id=ride.id, previous_status=previous, new_status="CANCELLED", triggered_by_user_id=admin_id,
                                    trigger_actor="ADMIN", notes=reason.strip(), metadata_json=json.dumps({"authorized_admin": True})))
        self.audit(admin_id, "RIDE_CANCELLED_BY_ADMIN", "rides", ride.id, {"previous_status": previous, "reason": reason.strip()})
        await self.db.commit()
        return {"ride_id": ride.id, "status": ride.status}

    async def list_fare_rules(
        self,
        include_drafts: bool = False,
        city_code: Optional[str] = None,
        district_code: Optional[str] = None,
        service_area_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        stmt = (
            select(FareRule, VehicleCategory, GeofenceZone.name)
            .join(VehicleCategory, FareRule.category_id == VehicleCategory.id)
            .outerjoin(GeofenceZone, FareRule.service_area_id == GeofenceZone.id)
        )
        if not include_drafts:
            stmt = stmt.where(FareRule.workflow_status != "DRAFT")

        clean_area = (service_area_id or "").strip()
        clean_city = (city_code or "").strip().upper()
        clean_district = (district_code or "").strip().upper()
        if clean_area:
            stmt = stmt.where(FareRule.service_area_id == clean_area)
        elif clean_city:
            city_entry = (await self.db.execute(
                select(MultiCityOperatingConfig).where(
                    func.upper(MultiCityOperatingConfig.city_code) == clean_city
                ).limit(1)
            )).scalar_one_or_none()
            registered_district = (
                (city_entry.district_code or "").strip().upper()
                if city_entry and city_entry.district_code else None
            )
            if clean_district and registered_district and clean_district != registered_district:
                raise HTTPException(422, "district_code does not match the selected city's registered district.")
            clean_district = registered_district or clean_district
            scope_filter = or_(
                and_(
                    FareRule.service_area_id.is_(None),
                    FareRule.city_code == clean_city,
                ),
                and_(
                    FareRule.service_area_id.is_not(None),
                    func.upper(GeofenceZone.city_code) == clean_city,
                ),
            )
            if clean_district:
                scope_filter = or_(
                    scope_filter,
                    and_(
                        FareRule.service_area_id.is_(None),
                        FareRule.city_code.is_(None),
                        func.upper(FareRule.district_code) == clean_district,
                    ),
                )
            stmt = stmt.where(scope_filter)
        elif clean_district:
            stmt = stmt.where(
                FareRule.service_area_id.is_(None),
                FareRule.city_code.is_(None),
                func.upper(FareRule.district_code) == clean_district,
            )

        rows = (await self.db.execute(
            stmt.order_by(VehicleCategory.sort_order.asc(), FareRule.version.desc(), FareRule.created_at.desc())
        )).all()
        now = datetime.now(timezone.utc)
        result: List[Dict[str, Any]] = []
        for rule, category, area_name in rows:
            effective_status = rule.workflow_status
            if rule.workflow_status == "ACTIVE":
                if not rule.is_active:
                    effective_status = "INACTIVE"
                else:
                    effective_from = rule.effective_from
                    effective_until = rule.effective_until
                    if effective_from and effective_from.tzinfo is None:
                        effective_from = effective_from.replace(tzinfo=timezone.utc)
                    if effective_until and effective_until.tzinfo is None:
                        effective_until = effective_until.replace(tzinfo=timezone.utc)
                    if effective_from and effective_from > now:
                        effective_status = "SCHEDULED"
                    elif effective_until and effective_until <= now:
                        effective_status = "EXPIRED"
                    else:
                        effective_status = "ACTIVE"
            result.append({
                "id": rule.id,
                "category_id": rule.category_id,
                "category_name": category.name,
                "category_code": category.code,
                "category_is_active": bool(category.is_active),
                "service_area_id": rule.service_area_id,
                "service_area_name": area_name,
                "city_code": rule.city_code,
                "district_code": rule.district_code,
                "version": rule.version,
                "base_fare_cents": rule.base_fare_cents,
                "per_km_cents": rule.per_km_cents,
                "per_minute_cents": rule.per_minute_cents,
                "minimum_fare_cents": rule.minimum_fare_cents,
                "cancellation_fee_cents": rule.cancellation_fee_cents,
                "tax_percentage": rule.tax_percentage,
                "amenities_fee_cents": rule.amenities_fee_cents,
                "grace_waiting_minutes": rule.grace_waiting_minutes,
                "per_minute_waiting_cents": rule.per_minute_waiting_cents,
                "shared_discount_percentage": rule.shared_discount_percentage,
                "fare_cap_cents": rule.fare_cap_cents,
                "surge_multiplier": rule.surge_multiplier,
                "inter_area_surcharge_cents": rule.inter_area_surcharge_cents,
                "inter_city_surcharge_cents": rule.inter_city_surcharge_cents,
                "inter_state_surcharge_cents": rule.inter_state_surcharge_cents,
                "outside_area_surcharge_cents": rule.outside_area_surcharge_cents,
                "workflow_status": rule.workflow_status,
                "effective_status": effective_status,
                "is_active": rule.is_active,
                "effective_from": rule.effective_from.isoformat() if rule.effective_from else None,
                "effective_until": rule.effective_until.isoformat() if rule.effective_until else None,
                "approved_by": rule.approved_by,
                "approval_reason": rule.approval_reason,
            })
        return result

    async def create_fare_draft(self, admin_id: str, values: Dict[str, Any]) -> Dict[str, Any]:
        bind = self.db.get_bind()
        if bind.dialect.name == "postgresql":
            # Serialize version allocation so concurrent admins cannot create the
            # same category/scope version number.
            await self.db.execute(text("SELECT pg_advisory_xact_lock(20261210, 1)"))
        category = await self.db.get(VehicleCategory, values["category_id"])
        if not category:
            raise HTTPException(404, "Vehicle category not found.")
        if not category.is_active:
            raise HTTPException(409, f"Vehicle category '{category.name}' is inactive and cannot receive new fare drafts.")

        service_area_id = (values.get("service_area_id") or "").strip() or None
        city_code = (values.get("city_code") or "").strip().upper() or None
        district_code = (values.get("district_code") or "").strip().upper() or None
        if service_area_id:
            if city_code or district_code:
                raise HTTPException(422, "A service-area tariff cannot also declare city or district scope.")
            zone = await self.db.get(GeofenceZone, service_area_id)
            if not zone or str(zone.zone_type or "").strip().upper() != "SERVICE_AREA":
                raise HTTPException(404, "Service area not found; area tariffs require a registered SERVICE_AREA boundary.")
            city_code = (zone.city_code or "").strip().upper()
            if not city_code:
                raise HTTPException(409, "The selected service area has no operating-city mapping.")
            city_entry = (await self.db.execute(
                select(MultiCityOperatingConfig).where(
                    func.upper(MultiCityOperatingConfig.city_code) == city_code
                ).limit(1)
            )).scalar_one_or_none()
            if not city_entry or not city_entry.is_active:
                raise HTTPException(409, "The selected service area's operating city is not active in the India directory.")
            if zone.is_active and str(zone.workflow_status or "").strip().upper() != "ACTIVE":
                raise HTTPException(409, "The selected active service area has an inconsistent approval lifecycle.")
        elif city_code:
            city_entry = (await self.db.execute(
                select(MultiCityOperatingConfig).where(
                    func.upper(MultiCityOperatingConfig.city_code) == city_code
                ).limit(1)
            )).scalar_one_or_none()
            if not city_entry or not city_entry.is_active:
                raise HTTPException(409, f"City '{city_code}' is not registered and active in the India operating directory.")
            registered_district = (
                (city_entry.district_code or "").strip().upper()
                if city_entry and city_entry.district_code else None
            )
            if district_code and registered_district and district_code != registered_district:
                raise HTTPException(409, "The selected district does not match the registered city-to-district mapping.")
            district_code = registered_district or district_code
        elif district_code:
            district_exists = (await self.db.execute(
                select(MultiCityOperatingConfig.id).where(
                    func.upper(MultiCityOperatingConfig.district_code) == district_code,
                    MultiCityOperatingConfig.is_active.is_(True),
                ).limit(1)
            )).scalar_one_or_none()
            if not district_exists:
                raise HTTPException(409, f"District '{district_code}' has no active operating-city directory entry.")
        else:
            raise HTTPException(422, "A fare draft must target a service area, city, or district.")

        # Versions are independent for service-area, city, and district scopes.
        ver_stmt = select(func.max(FareRule.version)).where(FareRule.category_id == category.id)
        if service_area_id:
            ver_stmt = ver_stmt.where(FareRule.service_area_id == service_area_id)
        elif city_code:
            ver_stmt = ver_stmt.where(
                FareRule.service_area_id.is_(None),
                FareRule.city_code == city_code,
                FareRule.district_code == district_code if district_code else FareRule.district_code.is_(None),
            )
        else:
            ver_stmt = ver_stmt.where(
                FareRule.service_area_id.is_(None),
                FareRule.city_code.is_(None),
                FareRule.district_code == district_code,
            )
        current = (await self.db.execute(ver_stmt)).scalar_one() or 0

        rule = FareRule(
            category_id=category.id,
            service_area_id=service_area_id,
            version=current + 1,
            base_fare_cents=values["base_fare_cents"],
            per_km_cents=values["per_km_cents"],
            per_minute_cents=values["per_minute_cents"],
            minimum_fare_cents=values["minimum_fare_cents"],
            surge_multiplier=values["surge_multiplier"],
            fare_cap_cents=values.get("fare_cap_cents"),
            cancellation_fee_cents=int(values.get("cancellation_fee_cents") or 0),
            tax_percentage=float(values.get("tax_percentage") or 0.0),
            amenities_fee_cents=int(values.get("amenities_fee_cents") or 0),
            grace_waiting_minutes=int(
                values.get("grace_waiting_minutes")
                if values.get("grace_waiting_minutes") is not None else 5
            ),
            per_minute_waiting_cents=int(values.get("per_minute_waiting_cents") or 0),
            shared_discount_percentage=float(values.get("shared_discount_percentage") or 0.0),
            inter_area_surcharge_cents=int(values.get("inter_area_surcharge_cents") or 0),
            inter_city_surcharge_cents=int(values.get("inter_city_surcharge_cents") or 0),
            inter_state_surcharge_cents=int(values.get("inter_state_surcharge_cents") or 0),
            outside_area_surcharge_cents=int(values.get("outside_area_surcharge_cents") or 0),
            city_code=city_code if not service_area_id else None,
            district_code=district_code if not service_area_id else None,
            is_active=False,
            workflow_status="DRAFT",
            effective_from=values["effective_from"],
            created_by=admin_id,
        )
        self.db.add(rule)
        await self.db.flush()
        self.audit(admin_id, "FARE_RULE_DRAFT_CREATED", "fare_rules", rule.id, {
            "version": rule.version,
            "category_id": category.id,
            "service_area_id": service_area_id,
            "city_code": rule.city_code,
            "district_code": rule.district_code,
        })
        await self.db.commit()
        return {
            "id": rule.id,
            "category_id": rule.category_id,
            "service_area_id": rule.service_area_id,
            "city_code": rule.city_code,
            "district_code": rule.district_code,
            "version": rule.version,
            "workflow_status": rule.workflow_status,
            "is_active": False,
            "effective_from": rule.effective_from.isoformat(),
        }

    async def approve_fare_draft(self, admin_id: str, rule_id: str, reason: str) -> Dict[str, Any]:
        rule = await self.db.get(FareRule, rule_id)
        if not rule or rule.workflow_status != "DRAFT":
            raise HTTPException(404, "Draft fare rule not found.")
        if len(reason.strip()) < 10:
            raise HTTPException(422, "Provide an approval reason of at least 10 characters.")
        rule.workflow_status, rule.approved_by, rule.approved_at, rule.approval_reason = "APPROVED", admin_id, datetime.now(timezone.utc), reason.strip()
        self.audit(admin_id, "FARE_RULE_APPROVED", "fare_rules", rule.id, {"version": rule.version, "city_code": rule.city_code, "reason": reason.strip()})
        await self.db.commit()
        return {"id": rule.id, "city_code": rule.city_code, "district_code": rule.district_code,
                "workflow_status": rule.workflow_status, "is_active": bool(rule.is_active),
                "approved_at": rule.approved_at.isoformat()}

    async def activate_fare_draft(self, admin_id: str, rule_id: str, effective_from: Optional[datetime] = None) -> Dict[str, Any]:
        bind = self.db.get_bind()
        if bind.dialect.name == "postgresql":
            # Serialize schedule changes across admins to prevent overlapping tariff windows.
            await self.db.execute(text("SELECT pg_advisory_xact_lock(20261210, 2)"))
        rule = (await self.db.execute(
            select(FareRule).where(FareRule.id == rule_id).with_for_update()
        )).scalar_one_or_none()
        if not rule or rule.workflow_status != "APPROVED":
            raise HTTPException(409, "Only an approved fare draft can be scheduled.")
        category = await self.db.get(VehicleCategory, rule.category_id)
        if not category or not category.is_active:
            raise HTTPException(409, "Cannot activate fare rule for an inactive vehicle category.")
        now = datetime.now(timezone.utc)
        if effective_from is None:
            effective_from = now
        elif effective_from.tzinfo is None:
            effective_from = effective_from.replace(tzinfo=timezone.utc)
        else:
            effective_from = effective_from.astimezone(timezone.utc)
        if effective_from < now:
            raise HTTPException(422, "Activation time must be now or in the future.")

        cur_stmt = select(FareRule).where(
            FareRule.category_id == rule.category_id,
            FareRule.is_active.is_(True),
            FareRule.workflow_status == "ACTIVE",
        ).with_for_update()
        if rule.service_area_id:
            cur_stmt = cur_stmt.where(FareRule.service_area_id == rule.service_area_id)
        elif rule.city_code is not None:
            cur_stmt = cur_stmt.where(
                FareRule.service_area_id.is_(None),
                func.upper(FareRule.city_code) == rule.city_code.upper(),
                (
                    func.upper(FareRule.district_code) == rule.district_code.upper()
                    if rule.district_code else FareRule.district_code.is_(None)
                ),
            )
        elif rule.district_code is not None:
            cur_stmt = cur_stmt.where(
                FareRule.service_area_id.is_(None),
                FareRule.city_code.is_(None),
                func.upper(FareRule.district_code) == rule.district_code.upper(),
            )
        else:
            cur_stmt = cur_stmt.where(
                FareRule.service_area_id.is_(None),
                FareRule.city_code.is_(None),
                FareRule.district_code.is_(None),
            )
        current = (await self.db.execute(cur_stmt)).scalars().all()

        pending = []
        current_window = []
        for old in current:
            start = old.effective_from
            end = old.effective_until
            if start and start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            if end and end.tzinfo is None:
                end = end.replace(tzinfo=timezone.utc)
            if start and start > now and end is None:
                pending.append(old)
            elif (start is None or start <= now) and (end is None or end > now):
                current_window.append(old)
        superseded_schedule_ids: List[str] = []
        for queued in pending:
            # Activating another separately approved draft explicitly replaces
            # the existing pending schedule for this exact tariff scope.
            queued.is_active = False
            queued.workflow_status = "APPROVED"
            superseded_schedule_ids.append(queued.id)
            self.audit(admin_id, "FARE_RULE_SCHEDULE_SUPERSEDED", "fare_rules", queued.id, {
                "superseded_by_rule_id": rule.id,
                "reason": "Replaced by a separately approved fare activation",
            })

        for old in current_window:
            old.effective_until = effective_from
            # A future version remains effective only after its scheduled start;
            # the previous version remains queryable until that exact instant.
            if effective_from <= now:
                old.is_active = False

        rule.effective_from = effective_from
        rule.effective_until = None
        rule.is_active = True
        rule.workflow_status = "ACTIVE"
        self.audit(admin_id, "FARE_RULE_ACTIVATION_SCHEDULED", "fare_rules", rule.id, {
            "effective_from": effective_from.isoformat(),
            "version": rule.version,
            "service_area_id": rule.service_area_id,
            "city_code": rule.city_code,
            "district_code": rule.district_code,
            "scheduled": effective_from > now,
        })
        await self.db.commit()
        return {
            "id": rule.id,
            "service_area_id": rule.service_area_id,
            "city_code": rule.city_code,
            "district_code": rule.district_code,
            "workflow_status": rule.workflow_status,
            "effective_status": "SCHEDULED" if effective_from > now else "ACTIVE",
            "is_active": True,
            "effective_from": effective_from.isoformat(),
            "scheduled": effective_from > now,
            "superseded_schedule_ids": superseded_schedule_ids,
        }

    async def update_runtime_fare_rule(self, admin_id: str, category_identifier: str, values: Dict[str, Any]) -> Dict[str, Any]:
        """
        Applies edits to an existing active city-specific fare rule.
        New city/district tariffs must use the audited draft -> approval -> activation workflow.
        """
        # Resolve category by ID or Code
        cat_stmt = select(VehicleCategory).where(
            or_(
                VehicleCategory.id == category_identifier,
                VehicleCategory.code == category_identifier,
                VehicleCategory.code == category_identifier.upper()
            )
        )
        category = (await self.db.execute(cat_stmt)).scalars().first()
        if not category:
            raise HTTPException(404, f"Vehicle category '{category_identifier}' not found.")
        if not category.is_active:
            raise HTTPException(409, f"Vehicle category '{category.name}' is inactive.")

        city_code = (values.get("city_code") or "").strip().upper()
        if not city_code:
            raise HTTPException(
                status_code=422,
                detail="city_code is required for a runtime tariff update. Select the operating city explicitly.",
            )

        city_entry = (await self.db.execute(
            select(MultiCityOperatingConfig).where(
                func.upper(MultiCityOperatingConfig.city_code) == city_code
            ).limit(1)
        )).scalar_one_or_none()
        if not city_entry or not city_entry.is_active:
            raise HTTPException(409, f"City '{city_code}' is not registered and active in the India operating directory.")

        # Runtime updates are edits only. New city/district tariffs must go through
        # draft -> approval -> activation; never fabricate a tariff from code defaults.
        current_stmt = select(FareRule).where(
            FareRule.category_id == category.id,
            FareRule.city_code == city_code,
            FareRule.is_active == True
        ).order_by(FareRule.effective_from.desc(), FareRule.version.desc())
        current_rule = (await self.db.execute(current_stmt)).scalars().first()
        if current_rule is None:
            raise HTTPException(
                409,
                "No active city-specific fare rule exists for this vehicle. Create a city or district fare draft, approve it, and activate it before live adjustments.",
            )

        # Convert rupee fields to cents if provided in rupees
        base_fare_cents = values.get("base_fare_cents")
        if base_fare_cents is None and "base_fare_rupees" in values and values["base_fare_rupees"] is not None:
            base_fare_cents = int(round(float(values["base_fare_rupees"]) * 100))
        if base_fare_cents is None and current_rule:
            base_fare_cents = current_rule.base_fare_cents

        per_km_cents = values.get("per_km_cents")
        if per_km_cents is None and "per_km_rupees" in values and values["per_km_rupees"] is not None:
            per_km_cents = int(round(float(values["per_km_rupees"]) * 100))
        if per_km_cents is None and current_rule:
            per_km_cents = current_rule.per_km_cents

        per_minute_cents = values.get("per_minute_cents")
        if per_minute_cents is None and "per_minute_rupees" in values and values["per_minute_rupees"] is not None:
            per_minute_cents = int(round(float(values["per_minute_rupees"]) * 100))
        if per_minute_cents is None and current_rule:
            per_minute_cents = current_rule.per_minute_cents

        minimum_fare_cents = values.get("minimum_fare_cents")
        if minimum_fare_cents is None and "minimum_fare_rupees" in values and values["minimum_fare_rupees"] is not None:
            minimum_fare_cents = int(round(float(values["minimum_fare_rupees"]) * 100))
        if minimum_fare_cents is None and current_rule:
            minimum_fare_cents = current_rule.minimum_fare_cents

        # Never provision an active tariff from implicit/example amounts. A new
        # city+vehicle pair must receive all four core prices explicitly.
        if current_rule is None:
            missing_core_prices = [
                label for label, amount in (
                    ("base_fare_rupees/base_fare_cents", base_fare_cents),
                    ("per_km_rupees/per_km_cents", per_km_cents),
                    ("per_minute_rupees/per_minute_cents", per_minute_cents),
                    ("minimum_fare_rupees/minimum_fare_cents", minimum_fare_cents),
                ) if amount is None
            ]
            if missing_core_prices:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"No active fare rule exists for city '{city_code}' and vehicle '{category.code}'. "
                        "Provide explicit values for: " + ", ".join(missing_core_prices) + "."
                    ),
                )

        cancellation_fee_cents = values.get("cancellation_fee_cents")
        if cancellation_fee_cents is None and "cancellation_fee_rupees" in values and values["cancellation_fee_rupees"] is not None:
            cancellation_fee_cents = int(round(float(values["cancellation_fee_rupees"]) * 100))
        if cancellation_fee_cents is None and current_rule:
            cancellation_fee_cents = current_rule.cancellation_fee_cents

        surge_multiplier = values.get("surge_multiplier")
        if surge_multiplier is None and current_rule:
            surge_multiplier = current_rule.surge_multiplier
        surge_multiplier = float(surge_multiplier or 1.0)

        fare_cap_cents = values.get("fare_cap_cents")
        if fare_cap_cents is None and "fare_cap_rupees" in values and values["fare_cap_rupees"] is not None:
            fare_cap_cents = int(round(float(values["fare_cap_rupees"]) * 100))
        if fare_cap_cents is None and current_rule:
            fare_cap_cents = current_rule.fare_cap_cents

        def _surcharge(field_prefix: str) -> int:
            cents_key = f"{field_prefix}_cents"
            rupees_key = f"{field_prefix}_rupees"
            if values.get(cents_key) is not None:
                return int(values[cents_key])
            if values.get(rupees_key) is not None:
                return int(round(float(values[rupees_key]) * 100))
            if current_rule is not None:
                return int(getattr(current_rule, cents_key, 0) or 0)
            return 0

        inter_area_surcharge_cents = _surcharge("inter_area_surcharge")
        inter_city_surcharge_cents = _surcharge("inter_city_surcharge")
        inter_state_surcharge_cents = _surcharge("inter_state_surcharge")
        outside_area_surcharge_cents = _surcharge("outside_area_surcharge")

        def _money_setting(cents_key: str, rupees_key: str, current_value: int) -> int:
            if values.get(cents_key) is not None:
                return int(values[cents_key])
            if values.get(rupees_key) is not None:
                return int(round(float(values[rupees_key]) * 100))
            return int(current_value or 0)

        cancellation_fee_cents = _money_setting(
            "cancellation_fee_cents", "cancellation_fee_rupees", current_rule.cancellation_fee_cents
        )
        amenities_fee_cents = _money_setting(
            "amenities_fee_cents", "amenities_fee_rupees", current_rule.amenities_fee_cents
        )
        per_minute_waiting_cents = _money_setting(
            "per_minute_waiting_cents", "per_minute_waiting_rupees", current_rule.per_minute_waiting_cents
        )
        grace_waiting_minutes = int(
            values.get("grace_waiting_minutes")
            if values.get("grace_waiting_minutes") is not None
            else current_rule.grace_waiting_minutes
        )
        shared_discount_percentage = float(
            values.get("shared_discount_percentage")
            if values.get("shared_discount_percentage") is not None
            else current_rule.shared_discount_percentage
        )
        tax_percentage = float(
            values.get("tax_percentage")
            if values.get("tax_percentage") is not None
            else current_rule.tax_percentage
        )

        now = datetime.now(timezone.utc)
        reason = values.get("reason", "Admin runtime tariff adjustment")

        # Deactivate previous active rules for this category and city with row-level lock to prevent concurrent races
        all_active_stmt = (
            select(FareRule)
            .where(
                FareRule.category_id == category.id,
                FareRule.city_code == city_code,
                FareRule.is_active == True
            )
            .with_for_update()
        )
        active_rules = (await self.db.execute(all_active_stmt)).scalars().all()
        for r in active_rules:
            r.is_active = False
            r.effective_until = now

        next_version = (current_rule.version + 1) if current_rule else 1
        new_rule = FareRule(
            id=str(uuid.uuid4()),
            category_id=category.id,
            city_code=city_code,
            district_code=current_rule.district_code,
            version=next_version,
            base_fare_cents=int(base_fare_cents),
            per_km_cents=int(per_km_cents),
            per_minute_cents=int(per_minute_cents),
            minimum_fare_cents=int(minimum_fare_cents),
            cancellation_fee_cents=cancellation_fee_cents,
            surge_multiplier=surge_multiplier,
            fare_cap_cents=fare_cap_cents,
            shared_discount_percentage=shared_discount_percentage,
            tax_percentage=tax_percentage,
            amenities_fee_cents=amenities_fee_cents,
            inter_area_surcharge_cents=inter_area_surcharge_cents,
            inter_city_surcharge_cents=inter_city_surcharge_cents,
            inter_state_surcharge_cents=inter_state_surcharge_cents,
            outside_area_surcharge_cents=outside_area_surcharge_cents,
            grace_waiting_minutes=grace_waiting_minutes,
            per_minute_waiting_cents=per_minute_waiting_cents,
            is_active=True,
            workflow_status="ACTIVE",
            effective_from=now,
            effective_until=None,
            created_by=admin_id,
            approved_by=admin_id,
            approved_at=now,
            approval_reason=reason
        )
        self.db.add(new_rule)
        await self.db.flush()

        self.audit(admin_id, "FARE_RULE_RUNTIME_UPDATED", "fare_rules", new_rule.id, {
            "category_id": category.id,
            "category_code": category.code,
            "city_code": city_code,
            "district_code": current_rule.district_code,
            "version": new_rule.version,
            "base_fare_cents": new_rule.base_fare_cents,
            "per_km_cents": new_rule.per_km_cents,
            "minimum_fare_cents": new_rule.minimum_fare_cents,
            "surge_multiplier": new_rule.surge_multiplier,
            "reason": reason
        })
        await self.db.commit()

        return {
            "id": new_rule.id,
            "category_id": new_rule.category_id,
            "category_code": category.code,
            "category_name": category.name,
            "city_code": new_rule.city_code,
            "version": new_rule.version,
            "base_fare_rupees": round(new_rule.base_fare_cents / 100.0, 2),
            "per_km_rupees": round(new_rule.per_km_cents / 100.0, 2),
            "per_minute_rupees": round(new_rule.per_minute_cents / 100.0, 2),
            "minimum_fare_rupees": round(new_rule.minimum_fare_cents / 100.0, 2),
            "surge_multiplier": new_rule.surge_multiplier,
            "cancellation_fee_rupees": round(new_rule.cancellation_fee_cents / 100.0, 2),
            "fare_cap_rupees": round(new_rule.fare_cap_cents / 100.0, 2) if new_rule.fare_cap_cents else None,
            "inter_area_surcharge_cents": new_rule.inter_area_surcharge_cents,
            "inter_city_surcharge_cents": new_rule.inter_city_surcharge_cents,
            "inter_state_surcharge_cents": new_rule.inter_state_surcharge_cents,
            "outside_area_surcharge_cents": new_rule.outside_area_surcharge_cents,
            "tax_percentage": new_rule.tax_percentage,
            "amenities_fee_rupees": round(new_rule.amenities_fee_cents / 100.0, 2),
            "grace_waiting_minutes": new_rule.grace_waiting_minutes,
            "per_minute_waiting_rupees": round(new_rule.per_minute_waiting_cents / 100.0, 2),
            "shared_discount_percentage": new_rule.shared_discount_percentage,
            "is_active": new_rule.is_active,
            "workflow_status": new_rule.workflow_status,
            "effective_from": new_rule.effective_from.isoformat()
        }

    async def update_runtime_surge(self, admin_id: str, surge_multiplier: float, category_id: Optional[str] = None, reason: str = "Corridor surge adjustment") -> Dict[str, Any]:
        """
        Updates surge multiplier across active fare rules or for a single vehicle category at runtime.
        """
        stmt = select(FareRule).where(FareRule.is_active == True, FareRule.workflow_status == "ACTIVE")
        if category_id:
            stmt = stmt.where(FareRule.category_id == category_id)

        rules = (await self.db.execute(stmt)).scalars().all()
        updated_count = 0
        for r in rules:
            r.surge_multiplier = surge_multiplier
            updated_count += 1

        self.audit(admin_id, "CORRIDOR_SURGE_UPDATED", "fare_rules", category_id or "ALL", {
            "surge_multiplier": surge_multiplier,
            "category_id": category_id,
            "updated_count": updated_count,
            "reason": reason
        })
        await self.db.commit()
        return {
            "surge_multiplier": surge_multiplier,
            "category_id": category_id or "ALL",
            "updated_count": updated_count,
            "status": "APPLIED_LIVE"
        }

    async def list_categories(self) -> List[Dict[str, Any]]:
        rows = (await self.db.execute(select(VehicleCategory).order_by(VehicleCategory.sort_order, VehicleCategory.name))).scalars().all()
        return [{"id": c.id, "code": c.code, "name": c.name, "description": c.description, "capacity": c.capacity, "is_active": c.is_active, "sort_order": c.sort_order} for c in rows]

    async def save_category(self, admin_id: str, category_id: Optional[str], values: Dict[str, Any]) -> Dict[str, Any]:
        category = await self.db.get(VehicleCategory, category_id) if category_id else None
        if category_id and not category:
            raise HTTPException(404, "Vehicle category not found.")
        if category is None:
            category = VehicleCategory(code=values["code"].strip().upper(), name=values["name"].strip(),
                                       capacity=values["capacity"], description=values["description"].strip(),
                                       sort_order=values["sort_order"], is_active=values["is_active"])
            self.db.add(category)
        else:
            for key in ("name", "capacity", "description", "sort_order", "is_active"):
                setattr(category, key, values[key])
        await self.db.flush()
        self.audit(admin_id, "VEHICLE_CATEGORY_SAVED", "vehicle_categories", category.id, values)
        await self.db.commit()
        return {"id": category.id, "code": category.code, "name": category.name, "capacity": category.capacity, "is_active": category.is_active}

    async def list_notes(self, subject_type: str, subject_id: str) -> List[Dict[str, Any]]:
        kind = subject_type.upper()
        if kind not in {"CUSTOMER", "DRIVER"}:
            raise HTTPException(422, "Notes are only supported for customer and driver records.")
        if kind == "CUSTOMER":
            from backend.domain.models import CustomerProfile
            profile = (await self.db.execute(select(CustomerProfile).where(CustomerProfile.user_id == subject_id))).scalar_one_or_none()
            if not profile: raise HTTPException(404, "Customer record not found.")
            subject_id = profile.id
        rows = (await self.db.execute(select(AdminRecordNote, User).join(User, User.id == AdminRecordNote.author_user_id)
                                     .where(AdminRecordNote.subject_type == subject_type.upper(), AdminRecordNote.subject_id == subject_id)
                                     .order_by(desc(AdminRecordNote.created_at)))).all()
        return [{"id": n.id, "note": n.note, "author": u.full_name, "created_at": n.created_at.isoformat()} for n, u in rows]

    async def add_note(self, admin_id: str, subject_type: str, subject_id: str, note: str) -> Dict[str, Any]:
        kind = subject_type.upper()
        if kind not in {"CUSTOMER", "DRIVER"} or len(note.strip()) < 3 or len(note) > 4000:
            raise HTTPException(422, "Select a customer/driver record and enter a 3 to 4,000 character note.")
        exists = False
        if kind == "CUSTOMER":
            from backend.domain.models import CustomerProfile
            profile = (await self.db.execute(select(CustomerProfile).where(CustomerProfile.user_id == subject_id))).scalar_one_or_none()
            exists = profile is not None
            if profile: subject_id = profile.id
        else:
            exists = await self.db.get(DriverProfile, subject_id) is not None
        if not exists:
            raise HTTPException(404, "Account record not found.")
        row = AdminRecordNote(subject_type=kind, subject_id=subject_id, author_user_id=admin_id, note=note.strip())
        self.db.add(row)
        self.audit(admin_id, "ADMIN_RECORD_NOTE_ADDED", f"{kind.lower()}_records", subject_id, {"note_id": row.id})
        await self.db.commit()
        await self.db.refresh(row)
        return {"id": row.id, "note": row.note, "created_at": row.created_at.isoformat()}

    async def list_calendar(self, start: Optional[datetime], end: Optional[datetime]) -> List[Dict[str, Any]]:
        stmt = select(AdminCalendarEvent).order_by(AdminCalendarEvent.event_date.asc())
        if start: stmt = stmt.where(AdminCalendarEvent.event_date >= start)
        if end: stmt = stmt.where(AdminCalendarEvent.event_date <= end)
        rows = (await self.db.execute(stmt.limit(250))).scalars().all()
        return [{"id": e.id, "title": e.title, "event_date": e.event_date.isoformat(), "event_type": e.event_type,
                 "zone_id": e.zone_id, "notes": e.notes} for e in rows]

    async def create_calendar_event(self, admin_id: str, title: str, event_date: datetime, event_type: str, zone_id: Optional[str], notes: Optional[str]) -> Dict[str, Any]:
        if event_date.tzinfo is None: event_date = event_date.replace(tzinfo=timezone.utc)
        if zone_id and not await self.db.get(GeofenceZone, zone_id):
            raise HTTPException(404, "Service zone not found.")
        row = AdminCalendarEvent(title=title.strip(), event_date=event_date, event_type=event_type, zone_id=zone_id, notes=notes, created_by=admin_id)
        self.db.add(row)
        self.audit(admin_id, "ADMIN_CALENDAR_EVENT_CREATED", "admin_calendar_events", None, {"title": title, "event_date": event_date.isoformat(), "event_type": event_type})
        await self.db.commit()
        await self.db.refresh(row)
        return {"id": row.id, "title": row.title, "event_date": row.event_date.isoformat(), "event_type": row.event_type}

    async def remove_calendar_event(self, admin_id: str, event_id: str) -> Dict[str, Any]:
        row = await self.db.get(AdminCalendarEvent, event_id)
        if not row: raise HTTPException(404, "Calendar entry not found.")
        self.audit(admin_id, "ADMIN_CALENDAR_EVENT_REMOVED", "admin_calendar_events", row.id, {"title": row.title})
        await self.db.delete(row)
        await self.db.commit()
        return {"id": event_id, "removed": True}

    async def list_sessions(self, user_id: str, current_session_id: str) -> List[Dict[str, Any]]:
        rows = (await self.db.execute(select(Session).where(Session.user_id == user_id, Session.is_revoked.is_(False)).order_by(desc(Session.created_at)))).scalars().all()
        return [{"id": s.id, "ip_address": s.ip_address, "user_agent": s.user_agent, "created_at": s.created_at.isoformat(),
                 "expires_at": s.expires_at.isoformat(), "is_current": s.id == current_session_id} for s in rows]

    async def revoke_session(self, admin_id: str, user_id: str, current_session_id: str, session_id: str) -> Dict[str, Any]:
        if session_id == current_session_id:
            raise HTTPException(409, "The current session cannot revoke itself from this action. Use Sign out.")
        row = (await self.db.execute(select(Session).where(Session.id == session_id, Session.user_id == user_id, Session.is_revoked.is_(False)))).scalar_one_or_none()
        if not row: raise HTTPException(404, "Active administrator session not found.")
        row.is_revoked = True
        from backend.infrastructure.cache.redis_client import redis_client
        await redis_client.set(f"revoked_session:{row.id}", "true", ex=86400 * 7)
        self.audit(admin_id, "ADMIN_SESSION_REVOKED", "sessions", row.id, {"target_user_id": user_id})
        await self.db.commit()
        return {"session_id": row.id, "is_revoked": True}

    async def role_permissions(self) -> List[Dict[str, str]]:
        rows = (await self.db.execute(select(AdminPermission).order_by(AdminPermission.category, AdminPermission.permission_key))).scalars().all()
        return [{"key": r.permission_key, "description": r.description, "category": r.category} for r in rows]

    async def list_roles(self) -> List[Dict[str, Any]]:
        roles = (await self.db.execute(select(AdminRole).order_by(AdminRole.name))).scalars().all()
        result = []
        for role in roles:
            keys = (await self.db.execute(select(AdminPermission.permission_key).join(AdminRolePermission, AdminRolePermission.permission_id == AdminPermission.id).where(AdminRolePermission.role_id == role.id))).scalars().all()
            count = int((await self.db.execute(select(func.count(AdminUserRole.id)).where(AdminUserRole.role_id == role.id))).scalar_one())
            result.append({"id": role.id, "name": role.name, "description": role.description, "permissions": list(keys), "assigned_admins": count})
        return result

    async def save_role(self, admin_id: str, role_id: Optional[str], name: str, description: str, permission_keys: List[str]) -> Dict[str, Any]:
        if len(name.strip()) < 3 or len(permission_keys) == 0 or len(set(permission_keys)) != len(permission_keys):
            raise HTTPException(422, "Role name and at least one distinct permission are required.")
        permissions = (await self.db.execute(select(AdminPermission).where(AdminPermission.permission_key.in_(permission_keys)))).scalars().all()
        if len(permissions) != len(permission_keys):
            raise HTTPException(422, "One or more permission keys are invalid.")
        role = await self.db.get(AdminRole, role_id) if role_id else None
        if role_id and (not role or role.is_superuser):
            raise HTTPException(404, "Editable role not found.")
        if not role:
            role = AdminRole(name=name.strip(), description=description.strip(), created_by=admin_id, is_superuser=False)
            self.db.add(role)
            await self.db.flush()
        else:
            role.name, role.description = name.strip(), description.strip()
            await self.db.execute(delete(AdminRolePermission).where(AdminRolePermission.role_id == role.id))
        self.db.add_all([AdminRolePermission(role_id=role.id, permission_id=p.id) for p in permissions])
        self.audit(admin_id, "ADMIN_ROLE_SAVED", "admin_roles", role.id, {"name": role.name, "permissions": permission_keys})
        await self.db.commit()
        return {"id": role.id, "name": role.name, "permissions": permission_keys}

    async def assign_role(self, admin_id: str, user_id: str, role_id: str) -> Dict[str, Any]:
        if user_id == admin_id:
            raise HTTPException(409, "Administrators cannot change their own role assignment.")
        user, role = await self.db.get(User, user_id), await self.db.get(AdminRole, role_id)
        if not user or user.role.lower() != "admin" or not role or role.is_superuser:
            raise HTTPException(404, "Administrator or assignable role not found.")
        existing = (await self.db.execute(select(AdminUserRole).where(AdminUserRole.user_id == user_id))).scalars().all()
        for item in existing: await self.db.delete(item)
        self.db.add(AdminUserRole(user_id=user_id, role_id=role_id, assigned_by=admin_id))
        self.audit(admin_id, "ADMIN_ROLE_ASSIGNED", "users", user_id, {"role_id": role_id, "role_name": role.name})
        await self.db.commit()
        return {"user_id": user_id, "role_id": role_id, "role_name": role.name}

    @staticmethod
    def _validate_coordinate_list(raw: Any) -> List[Dict[str, float]]:
        if not isinstance(raw, list) or len(raw) < 3 or len(raw) > 10000:
            raise ValueError("A service boundary requires 3 to 10000 vertices.")
        points: List[Dict[str, float]] = []
        for point in raw:
            if not isinstance(point, dict):
                raise ValueError("Boundary vertex must be a coordinate object.")
            lat = float(point["lat"])
            lng = float(point["lng"])
            if not math.isfinite(lat) or not math.isfinite(lng):
                raise ValueError("Boundary coordinate must be finite.")
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
                raise ValueError("Boundary coordinate outside valid range.")
            points.append({"lat": lat, "lng": lng})
        if len({(p["lat"], p["lng"]) for p in points}) < 3:
            raise ValueError("Boundary requires at least three distinct points.")
        area2 = sum(
            points[i]["lng"] * points[(i + 1) % len(points)]["lat"]
            - points[(i + 1) % len(points)]["lng"] * points[i]["lat"]
            for i in range(len(points))
        )
        if abs(area2) <= 1e-12:
            raise ValueError("Boundary polygon vertices cannot be collinear.")
        from shapely.geometry import Polygon
        polygon = Polygon([(point["lng"], point["lat"]) for point in points])
        if not polygon.is_valid or polygon.area <= 1e-12:
            raise ValueError("Boundary polygon must be a valid, non-self-intersecting polygon.")
        return points

    @staticmethod
    def _validate_geometry_input(raw: Any):
        try:
            return validate_boundary_input(raw, max_vertices=MAX_STORED_BOUNDARY_VERTICES)
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @classmethod
    def _parse_zone_coordinates(cls, coordinates_json: str) -> Any:
        raw = json.loads(coordinates_json)
        normalized, _geometry = validate_boundary_input(raw, max_vertices=MAX_STORED_BOUNDARY_VERTICES)
        return normalized

    @classmethod
    def _require_valid_zone_coordinates(cls, zone: GeofenceZone):
        try:
            return parse_stored_geometry(zone.coordinates_json)
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise HTTPException(
                503,
                f"Active geofence '{zone.name}' has invalid polygon data; operation blocked.",
            ) from exc

    async def _get_geofence_for_update(self, zone_id: str) -> Optional[GeofenceZone]:
        return (await self.db.execute(
            select(GeofenceZone)
            .where(GeofenceZone.id == zone_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )).scalar_one_or_none()

    async def _ensure_can_deactivate_service_area(self, zone: GeofenceZone) -> None:
        if str(zone.zone_type or "").strip().upper() != "SERVICE_AREA" or not zone.is_active:
            return
        active_ride_id = (await self.db.execute(
            select(Ride.id).where(
                Ride.service_area_id == zone.id,
                Ride.status.in_(ACTIVE_RIDE_STATUSES),
            ).limit(1)
        )).scalar_one_or_none()
        if active_ride_id is not None:
            raise HTTPException(
                409,
                "Cannot deactivate an operational service area while active rides are in progress or awaiting dispatch.",
            )
        active_pool_id = (await self.db.execute(
            select(PooledTrip.id).where(
                PooledTrip.service_area_id == zone.id,
                PooledTrip.status.in_(("OPEN", "ACTIVE", "FULL")),
            ).limit(1)
        )).scalar_one_or_none()
        if active_pool_id is not None:
            raise HTTPException(
                409,
                "Cannot deactivate an operational service area while active pooled trips are open or in progress.",
            )

    async def list_geofences(
        self,
        *,
        include_geometry: bool = False,
        state_code: Optional[str] = None,
        city_code: Optional[str] = None,
        zone_type: Optional[str] = None,
        limit: int = 1000,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """Return a light national directory; geometry is fetched on demand.

        Hundreds of district polygons contain millions of vertices. The
        national directory is metadata-only by default. Geometry is loaded
        separately for a selected zone; bulk geometry requests are capped so a
        dashboard refresh cannot hydrate the entire India polygon dataset.
        """
        if include_geometry and limit > 25:
            raise HTTPException(
                422,
                "Bulk geofence geometry is limited to 25 zones per request. "
                "Use metadata listing and fetch /geofences/{zone_id} for selected geometry.",
            )
        stmt = select(GeofenceZone)
        if state_code:
            stmt = stmt.where(func.upper(GeofenceZone.state_code) == state_code.strip().upper())
        if city_code:
            stmt = stmt.where(func.upper(GeofenceZone.city_code) == city_code.strip().upper())
        if zone_type:
            stmt = stmt.where(func.upper(GeofenceZone.zone_type) == zone_type.strip().upper())
        stmt = (
            stmt.order_by(GeofenceZone.state_code.asc(), GeofenceZone.name.asc(), GeofenceZone.id.asc())
            .offset(max(0, offset))
            .limit(min(1000, max(1, limit)))
        )
        if include_geometry:
            zones = (await self.db.execute(stmt)).scalars().all()
        else:
            # Do not select coordinates_json for national SERVICE_AREA rows.
            # The full district geometry payload is loaded only by the detail API.
            from types import SimpleNamespace
            meta_stmt = select(
                GeofenceZone.id,
                GeofenceZone.name,
                GeofenceZone.zone_type,
                GeofenceZone.city_code,
                GeofenceZone.state_code,
                GeofenceZone.is_active,
                GeofenceZone.workflow_status,
                GeofenceZone.submitted_by,
                GeofenceZone.submitted_at,
                GeofenceZone.reviewed_by,
                GeofenceZone.reviewed_at,
                GeofenceZone.approval_reason,
                GeofenceZone.surge_multiplier,
                GeofenceZone.max_trip_distance_km,
                GeofenceZone.allow_cross_area_trips,
                GeofenceZone.allow_inter_city_trips,
                GeofenceZone.allow_inter_state_trips,
                GeofenceZone.outside_destination_policy,
                GeofenceZone.max_outside_drop_distance_km,
            )
            if state_code:
                meta_stmt = meta_stmt.where(func.upper(GeofenceZone.state_code) == state_code.strip().upper())
            if city_code:
                meta_stmt = meta_stmt.where(func.upper(GeofenceZone.city_code) == city_code.strip().upper())
            if zone_type:
                meta_stmt = meta_stmt.where(func.upper(GeofenceZone.zone_type) == zone_type.strip().upper())
            metadata_rows = (await self.db.execute(
                meta_stmt.order_by(GeofenceZone.state_code.asc(), GeofenceZone.name.asc(), GeofenceZone.id.asc())
                .offset(max(0, offset))
                .limit(min(1000, max(1, limit)))
            )).all()
            zones = [SimpleNamespace(**dict(row._mapping)) for row in metadata_rows]

            # Keep the prior fail-closed behavior for active restricted/surge
            # geofences without fetching the hundreds of district JSON blobs.
            restricted_stmt = select(GeofenceZone).where(
                GeofenceZone.is_active.is_(True),
                GeofenceZone.zone_type != "SERVICE_AREA",
            )
            if state_code:
                restricted_stmt = restricted_stmt.where(func.upper(GeofenceZone.state_code) == state_code.strip().upper())
            if city_code:
                restricted_stmt = restricted_stmt.where(func.upper(GeofenceZone.city_code) == city_code.strip().upper())
            if zone_type:
                restricted_stmt = restricted_stmt.where(func.upper(GeofenceZone.zone_type) == zone_type.strip().upper())
            restricted_zones = (await self.db.execute(restricted_stmt)).scalars().all()
            for restricted_zone in restricted_zones:
                self._require_valid_zone_coordinates(restricted_zone)

        items: List[Dict[str, Any]] = []
        for z in zones:
            geometry = None
            coordinates: Any = []
            if include_geometry:
                try:
                    raw = json.loads(z.coordinates_json)
                    normalized, parsed_geometry = validate_boundary_input(
                        raw,
                        max_vertices=50_000,
                    )
                    coordinates = normalized
                    geometry = geometry_to_geojson(parsed_geometry)
                except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                    if z.is_active:
                        self._require_valid_zone_coordinates(z)
                    coordinates = []
            items.append({
                "id": z.id,
                "name": z.name,
                "zone_type": z.zone_type,
                "city_code": z.city_code,
                "state_code": getattr(z, "state_code", None),
                "coordinates": coordinates,
                "geometry": geometry,
                "geometry_type": geometry.get("type") if geometry else None,
                "is_active": z.is_active,
                "workflow_status": (
                    getattr(z, "workflow_status", "ACTIVE" if z.is_active else "DRAFT")
                    if z.zone_type == "SERVICE_AREA"
                    else ("ACTIVE" if z.is_active else "INACTIVE")
                ),
                "submitted_by": getattr(z, "submitted_by", None),
                "submitted_at": z.submitted_at.isoformat() if getattr(z, "submitted_at", None) else None,
                "reviewed_by": getattr(z, "reviewed_by", None),
                "reviewed_at": z.reviewed_at.isoformat() if getattr(z, "reviewed_at", None) else None,
                "approval_reason": getattr(z, "approval_reason", None),
                "surge_multiplier": z.surge_multiplier,
                "max_trip_distance_km": float(getattr(z, "max_trip_distance_km", 50.0) or 50.0),
                "allow_cross_area_trips": bool(getattr(z, "allow_cross_area_trips", True)),
                "allow_inter_city_trips": bool(getattr(z, "allow_inter_city_trips", True)),
                "allow_inter_state_trips": bool(getattr(z, "allow_inter_state_trips", False)),
                "outside_destination_policy": getattr(z, "outside_destination_policy", "DENY") or "DENY",
                "max_outside_drop_distance_km": getattr(z, "max_outside_drop_distance_km", None),
            })
        return items

    async def get_geofence_detail(self, zone_id: str) -> Dict[str, Any]:
        zone = await self.db.get(GeofenceZone, zone_id)
        if not zone:
            raise HTTPException(404, "Geofence zone not found.")
        try:
            coordinates = json.loads(zone.coordinates_json)
            normalized, parsed_geometry = validate_boundary_input(coordinates, max_vertices=50_000)
            geometry = geometry_to_geojson(parsed_geometry)
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise HTTPException(503, "Geofence geometry is invalid and cannot be edited or previewed.") from exc
        return {
            "id": zone.id,
            "name": zone.name,
            "zone_type": zone.zone_type,
            "city_code": zone.city_code,
            "state_code": zone.state_code,
            "coordinates": normalized,
            "geometry": geometry,
            "geometry_type": geometry.get("type"),
            "is_active": zone.is_active,
            "workflow_status": zone.workflow_status,
            "submitted_by": zone.submitted_by,
            "submitted_at": zone.submitted_at.isoformat() if zone.submitted_at else None,
            "reviewed_by": zone.reviewed_by,
            "reviewed_at": zone.reviewed_at.isoformat() if zone.reviewed_at else None,
            "approval_reason": zone.approval_reason,
            "surge_multiplier": zone.surge_multiplier,
            "max_trip_distance_km": float(zone.max_trip_distance_km or 50.0),
            "allow_cross_area_trips": bool(zone.allow_cross_area_trips),
            "allow_inter_city_trips": bool(zone.allow_inter_city_trips),
            "allow_inter_state_trips": bool(zone.allow_inter_state_trips),
            "outside_destination_policy": zone.outside_destination_policy or "DENY",
            "max_outside_drop_distance_km": zone.max_outside_drop_distance_km,
        }

    @staticmethod
    def _orientation(a: Dict[str, float], b: Dict[str, float], c: Dict[str, float]) -> float:
        return (b["lng"] - a["lng"]) * (c["lat"] - a["lat"]) - (b["lat"] - a["lat"]) * (c["lng"] - a["lng"])

    @classmethod
    def polygons_overlap(cls, a: Any, b: Any) -> bool:
        def geometry(value: Any):
            if hasattr(value, "geom_type"):
                return value
            return validate_boundary_input(value, max_vertices=MAX_STORED_BOUNDARY_VERTICES)[1]

        # Shared borders have zero intersection area and are valid; only a
        # positive-area overlap blocks operational service-area activation.
        return geometries_overlap(geometry(a), geometry(b))

    async def geofence_preview(self, coordinates: Any, zone_id: Optional[str] = None) -> List[Dict[str, str]]:
        _normalized, candidate_geometry = self._validate_geometry_input(coordinates)
        zones = (await self.db.execute(select(GeofenceZone).where(GeofenceZone.is_active.is_(True)))).scalars().all()
        overlaps: List[Dict[str, str]] = []
        for z in zones:
            if z.id == zone_id:
                continue
            existing_geometry = self._require_valid_zone_coordinates(z)
            if self.polygons_overlap(candidate_geometry, existing_geometry):
                overlaps.append({"id": z.id, "name": z.name, "zone_type": z.zone_type})
        return overlaps

    async def _active_service_area_overlaps(self, coordinates: Any, zone_id: Optional[str] = None) -> List[str]:
        candidate_geometry = (
            coordinates if hasattr(coordinates, "geom_type") else validate_boundary_input(
                coordinates, max_vertices=MAX_STORED_BOUNDARY_VERTICES
            )[1]
        )
        stmt = select(GeofenceZone).where(
            GeofenceZone.zone_type == "SERVICE_AREA",
            GeofenceZone.is_active.is_(True),
        )
        if zone_id:
            stmt = stmt.where(GeofenceZone.id != zone_id)
        zones = (await self.db.execute(stmt)).scalars().all()
        return [
            zone.name for zone in zones
            if self.polygons_overlap(candidate_geometry, self._require_valid_zone_coordinates(zone))
        ]

    async def _require_registered_active_city(self, city_code: str) -> MultiCityOperatingConfig:
        city_entry = (await self.db.execute(
            select(MultiCityOperatingConfig).where(
                func.upper(MultiCityOperatingConfig.city_code) == city_code.upper()
            ).limit(1)
        )).scalar_one_or_none()
        if not city_entry or not city_entry.is_active:
            raise HTTPException(
                409,
                f"Operational SERVICE_AREA configuration requires active directory city '{city_code}'. Register and activate it in India Operations first.",
            )
        return city_entry

    async def save_geofence(self, admin_id: str, zone_id: Optional[str], values: Dict[str, Any], commit: bool = True) -> Dict[str, Any]:
        zone_type = str(values.get("zone_type") or "").strip().upper()
        clean_city = (values.get("city_code") or "").strip().upper() or None
        is_active = bool(values.get("is_active"))
        if zone_type == "SERVICE_AREA" and not clean_city:
            raise HTTPException(422, "An operational service area requires a city code for tariff mapping.")
        boundary_payload, boundary_geometry = self._validate_geometry_input(values["coordinates"])
        zone = await self._get_geofence_for_update(zone_id) if zone_id else None
        if zone_id and not zone:
            raise HTTPException(404, "Service zone not found.")
        resolved_state = (values.get("state_code") or "").strip().upper() or None
        if zone_type == "SERVICE_AREA":
            existing_city = (zone.city_code or "").strip().upper() if zone is not None else None
            if zone is None or is_active or clean_city != existing_city:
                city_entry = await self._require_registered_active_city(clean_city)
                if not resolved_state and city_entry.state_code:
                    resolved_state = city_entry.state_code.strip().upper()
            if is_active:
                raise HTTPException(409, "SERVICE_AREA activation must use the approved Draft -> Review -> Approval workflow.")
        if zone is not None and (not is_active or zone_type != "SERVICE_AREA"):
            await self._ensure_can_deactivate_service_area(zone)
        overlaps = await self.geofence_preview(boundary_payload, zone_id)
        if zone_type == "SERVICE_AREA" and is_active:
            active_areas = (await self.db.execute(
                select(GeofenceZone).where(
                    GeofenceZone.zone_type == "SERVICE_AREA",
                    GeofenceZone.is_active.is_(True),
                    GeofenceZone.id != (zone_id or ""),
                )
            )).scalars().all()
            conflicting = [
                area.name for area in active_areas
                if self.polygons_overlap(boundary_geometry, self._require_valid_zone_coordinates(area))
            ]
            if conflicting:
                raise HTTPException(
                    409,
                    "Operational service areas cannot overlap: " + ", ".join(conflicting[:5]),
                )
        if not zone:
            previous = None
        else:
            try:
                prev_coords = self._parse_zone_coordinates(zone.coordinates_json)
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                prev_coords = None
            previous = {
                "name": zone.name,
                "zone_type": zone.zone_type,
                "city_code": zone.city_code,
                "coordinates": prev_coords,
                "is_active": zone.is_active,
            }
        outside_policy = str(values.get("outside_destination_policy") or (getattr(zone, "outside_destination_policy", "DENY") if zone else "DENY")).strip().upper()
        if outside_policy not in {"DENY", "ALLOW_DROP_ONLY"}:
            raise HTTPException(422, "outside_destination_policy must be DENY or ALLOW_DROP_ONLY.")
        max_trip_dist = float(values.get("max_trip_distance_km") if values.get("max_trip_distance_km") is not None else (getattr(zone, "max_trip_distance_km", 50.0) if zone else 50.0))
        if max_trip_dist <= 0 or max_trip_dist > 1000:
            raise HTTPException(422, "max_trip_distance_km must be between 0.1 and 1000.")
        allow_cross = bool(values.get("allow_cross_area_trips") if values.get("allow_cross_area_trips") is not None else (getattr(zone, "allow_cross_area_trips", True) if zone else True))
        allow_inter_city = bool(values.get("allow_inter_city_trips") if values.get("allow_inter_city_trips") is not None else (getattr(zone, "allow_inter_city_trips", True) if zone else True))
        allow_inter_state = bool(values.get("allow_inter_state_trips") if values.get("allow_inter_state_trips") is not None else (getattr(zone, "allow_inter_state_trips", False) if zone else False))
        max_outside_drop = values.get("max_outside_drop_distance_km") if "max_outside_drop_distance_km" in values else (getattr(zone, "max_outside_drop_distance_km", None) if zone else None)

        if not zone:
            zone = GeofenceZone(
                name=values["name"].strip(),
                zone_type=zone_type,
                city_code=clean_city,
                state_code=resolved_state,
                coordinates_json=json.dumps(boundary_payload, ensure_ascii=False, separators=(",", ":")),
                surge_multiplier=values["surge_multiplier"],
                is_active=is_active,
                workflow_status=("DRAFT" if not is_active else "ACTIVE") if zone_type == "SERVICE_AREA" else ("ACTIVE" if is_active else "INACTIVE"),
                max_trip_distance_km=max_trip_dist,
                allow_cross_area_trips=allow_cross,
                allow_inter_city_trips=allow_inter_city,
                allow_inter_state_trips=allow_inter_state,
                outside_destination_policy=outside_policy,
                max_outside_drop_distance_km=max_outside_drop,
            )
            self.db.add(zone)
        else:
            zone.name, zone.zone_type, zone.coordinates_json = (
                values["name"].strip(),
                zone_type,
                json.dumps(boundary_payload, ensure_ascii=False, separators=(",", ":")),
            )
            zone.city_code = clean_city
            if resolved_state is not None:
                zone.state_code = resolved_state
            zone.surge_multiplier, zone.is_active = values["surge_multiplier"], is_active
            zone.max_trip_distance_km = max_trip_dist
            zone.allow_cross_area_trips = allow_cross
            zone.allow_inter_city_trips = allow_inter_city
            zone.allow_inter_state_trips = allow_inter_state
            zone.outside_destination_policy = outside_policy
            zone.max_outside_drop_distance_km = max_outside_drop
        await self.db.flush()
        current = {
            "name": zone.name,
            "zone_type": zone.zone_type,
            "city_code": zone.city_code,
            "state_code": zone.state_code,
            "coordinates": boundary_payload,
            "geometry_type": boundary_geometry.geom_type,
            "is_active": zone.is_active,
        }
        action = "CREATED" if previous is None else ("ACTIVATED" if not previous["is_active"] and zone.is_active else "DEACTIVATED" if previous["is_active"] and not zone.is_active else "UPDATED")
        self.db.add(GeofenceZoneAudit(zone_id=zone.id, admin_user_id=admin_id, action=action,
            previous_state_json=json.dumps(previous) if previous else None, new_state_json=json.dumps(current)))
        self.audit(admin_id, "SERVICE_ZONE_SAVED", "geofence_zones", zone.id, {"name": zone.name, "zone_type": zone.zone_type, "city_code": zone.city_code, "is_active": zone.is_active, "overlap_warning_count": len(overlaps)})
        if commit:
            await self.db.commit()
        return {
            "id": zone.id, "name": zone.name, "zone_type": zone.zone_type, "city_code": zone.city_code,
            "state_code": zone.state_code, "is_active": zone.is_active,
            "workflow_status": (
                getattr(zone, "workflow_status", "ACTIVE" if zone.is_active else "DRAFT")
                if zone.zone_type == "SERVICE_AREA"
                else ("ACTIVE" if zone.is_active else "INACTIVE")
            ),
            "overlap_warnings": overlaps,
            "coordinates": boundary_payload,
            "geometry": geometry_to_geojson(boundary_geometry),
            "geometry_type": boundary_geometry.geom_type,
            "max_trip_distance_km": zone.max_trip_distance_km, "outside_destination_policy": zone.outside_destination_policy,
        }

    async def submit_geofence_review(self, admin_id: str, zone_id: str) -> Dict[str, Any]:
        zone = await self._get_geofence_for_update(zone_id)
        if not zone or zone.zone_type != "SERVICE_AREA":
            raise HTTPException(404, "Draft service area not found.")
        if zone.workflow_status != "DRAFT" or zone.is_active:
            raise HTTPException(409, "Only an inactive DRAFT service area can be submitted for review.")
        coordinates = self._require_valid_zone_coordinates(zone)
        await self._require_registered_active_city((zone.city_code or "").strip().upper())
        overlaps = await self._active_service_area_overlaps(coordinates, zone.id)
        if overlaps:
            raise HTTPException(409, "Service-area draft overlaps active SERVICE_AREA polygons: " + ", ".join(overlaps[:5]))
        now = datetime.now(timezone.utc)
        zone.workflow_status = "IN_REVIEW"
        zone.submitted_by = admin_id
        zone.submitted_at = now
        zone.reviewed_by = None
        zone.reviewed_at = None
        zone.approval_reason = None
        self.db.add(GeofenceZoneAudit(zone_id=zone.id, admin_user_id=admin_id, action="SUBMITTED",
            previous_state_json=json.dumps({"workflow_status": "DRAFT", "is_active": False}),
            new_state_json=json.dumps({"workflow_status": "IN_REVIEW", "is_active": False, "submitted_at": now.isoformat()})))
        self.audit(admin_id, "SERVICE_AREA_SUBMITTED_FOR_REVIEW", "geofence_zones", zone.id, {"city_code": zone.city_code})
        await self.db.commit()
        return {"id": zone.id, "workflow_status": zone.workflow_status, "is_active": zone.is_active, "submitted_at": now.isoformat()}

    async def approve_geofence_review(self, admin_id: str, zone_id: str, reason: str) -> Dict[str, Any]:
        zone = await self._get_geofence_for_update(zone_id)
        if not zone or zone.zone_type != "SERVICE_AREA":
            raise HTTPException(404, "Service-area review not found.")
        if zone.workflow_status != "IN_REVIEW" or zone.is_active:
            raise HTTPException(409, "Only an inactive service area in IN_REVIEW can be approved.")
        if not zone.submitted_by:
            raise HTTPException(409, "Service-area submission metadata is missing; submit the draft again.")
        if zone.submitted_by == admin_id:
            raise HTTPException(403, "The submitting administrator cannot approve the same service-area boundary.")
        if len((reason or "").strip()) < 10:
            raise HTTPException(422, "Provide an approval reason of at least 10 characters.")
        self._require_valid_zone_coordinates(zone)
        await self._require_registered_active_city((zone.city_code or "").strip().upper())
        zone.workflow_status = "APPROVED"
        zone.reviewed_by = admin_id
        zone.reviewed_at = datetime.now(timezone.utc)
        zone.approval_reason = reason.strip()
        self.db.add(GeofenceZoneAudit(zone_id=zone.id, admin_user_id=admin_id, action="APPROVED",
            previous_state_json=json.dumps({"workflow_status": "IN_REVIEW", "is_active": False}),
            new_state_json=json.dumps({"workflow_status": "APPROVED", "is_active": False, "reason": reason.strip()})))
        self.audit(admin_id, "SERVICE_AREA_APPROVED", "geofence_zones", zone.id, {"city_code": zone.city_code, "submitted_by": zone.submitted_by, "reason": reason.strip()})
        await self.db.commit()
        return {"id": zone.id, "workflow_status": zone.workflow_status, "is_active": zone.is_active, "reviewed_at": zone.reviewed_at.isoformat()}

    async def activate_approved_geofence(self, admin_id: str, zone_id: str) -> Dict[str, Any]:
        bind = self.db.get_bind()
        if bind.dialect.name == "postgresql":
            # Serialize activations so concurrent admins cannot activate
            # overlapping SERVICE_AREA polygons in separate transactions.
            await self.db.execute(text("SELECT pg_advisory_xact_lock(20261209, 1)"))
        zone = await self._get_geofence_for_update(zone_id)
        if not zone or zone.zone_type != "SERVICE_AREA":
            raise HTTPException(404, "Approved service area not found.")
        if zone.workflow_status != "APPROVED" or zone.is_active:
            raise HTTPException(409, "Only an inactive APPROVED service area can be activated.")
        if not zone.submitted_by or not zone.reviewed_by or zone.submitted_by == zone.reviewed_by:
            raise HTTPException(409, "A valid independent review record is required before activation.")
        coordinates = self._require_valid_zone_coordinates(zone)
        await self._require_registered_active_city((zone.city_code or "").strip().upper())
        overlaps = await self._active_service_area_overlaps(coordinates, zone.id)
        if overlaps:
            raise HTTPException(409, "Service-area polygon overlaps active SERVICE_AREA polygons: " + ", ".join(overlaps[:5]))
        zone.is_active = True
        zone.workflow_status = "ACTIVE"
        self.db.add(GeofenceZoneAudit(zone_id=zone.id, admin_user_id=admin_id, action="ACTIVATED",
            previous_state_json=json.dumps({"workflow_status": "APPROVED", "is_active": False}),
            new_state_json=json.dumps({"workflow_status": "ACTIVE", "is_active": True})))
        self.audit(admin_id, "SERVICE_AREA_ACTIVATED", "geofence_zones", zone.id, {"city_code": zone.city_code, "approved_by": zone.reviewed_by})
        await self.db.commit()
        return {"id": zone.id, "workflow_status": zone.workflow_status, "is_active": zone.is_active}

    async def delete_geofence(self, admin_id: str, zone_id: str) -> Dict[str, Any]:
        zone = await self._get_geofence_for_update(zone_id)
        if not zone:
            raise HTTPException(404, "Service zone not found.")
        await self._ensure_can_deactivate_service_area(zone)
        try:
            prev_coords = self._parse_zone_coordinates(zone.coordinates_json)
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            prev_coords = None
        previous = {
            "name": zone.name,
            "zone_type": zone.zone_type,
            "city_code": zone.city_code,
            "coordinates": prev_coords,
            "is_active": zone.is_active,
        }
        zone.is_active = False
        if zone.zone_type == "SERVICE_AREA":
            zone.workflow_status = "DEACTIVATED"
        self.db.add(GeofenceZoneAudit(zone_id=zone.id, admin_user_id=admin_id, action="DEACTIVATED",
            previous_state_json=json.dumps(previous), new_state_json=json.dumps({**previous, "is_active": False})))
        self.audit(admin_id, "SERVICE_ZONE_DEACTIVATED", "geofence_zones", zone.id, {"name": zone.name, "zone_type": zone.zone_type, "city_code": zone.city_code})
        await self.db.commit()
        return {
            "id": zone.id,
            "zone_id": zone.id,
            "name": zone.name,
            "zone_type": zone.zone_type,
            "city_code": zone.city_code,
            "is_active": False,
            "status": "DEACTIVATED",
        }

    async def list_geofence_audits(self, zone_id: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        stmt = select(GeofenceZoneAudit, User.full_name, GeofenceZone.name).join(User, User.id == GeofenceZoneAudit.admin_user_id).join(GeofenceZone, GeofenceZone.id == GeofenceZoneAudit.zone_id).order_by(desc(GeofenceZoneAudit.created_at)).limit(min(500, max(1, limit)))
        if zone_id:
            stmt = stmt.where(GeofenceZoneAudit.zone_id == zone_id)
        return [{"id": audit.id, "zone_id": audit.zone_id, "zone_name": name, "admin_name": admin_name,
                 "action": audit.action, "previous_state": json.loads(audit.previous_state_json) if audit.previous_state_json else None,
                 "new_state": json.loads(audit.new_state_json) if audit.new_state_json else None,
                 "created_at": audit.created_at.isoformat()} for audit, admin_name, name in (await self.db.execute(stmt)).all()]

    # ==================== PAN-INDIA CORRIDORS & COVERAGE MONITOR ====================

    async def list_corridors(self, active_only: bool = False) -> List[Dict[str, Any]]:
        from backend.domain.models import ServiceAreaCorridor

        stmt = select(ServiceAreaCorridor).order_by(ServiceAreaCorridor.created_at.desc())
        if active_only:
            stmt = stmt.where(ServiceAreaCorridor.is_active.is_(True))
        rows = (await self.db.execute(stmt)).scalars().all()
        return [
            {
                "id": c.id,
                "name": c.name,
                "corridor_type": c.corridor_type,
                "origin_zone_id": c.origin_zone_id,
                "destination_zone_id": c.destination_zone_id,
                "origin_city_code": c.origin_city_code,
                "destination_city_code": c.destination_city_code,
                "is_bidirectional": bool(c.is_bidirectional),
                "allow_inactive_destination": bool(c.allow_inactive_destination),
                "max_distance_km": c.max_distance_km,
                "inter_area_surcharge_cents": c.inter_area_surcharge_cents,
                "inter_area_surcharge_rupees": round(c.inter_area_surcharge_cents / 100.0, 2),
                "fare_multiplier": c.fare_multiplier,
                "per_km_override_cents": c.per_km_override_cents,
                "is_active": bool(c.is_active),
                "created_at": c.created_at.isoformat() if c.created_at else None,
            }
            for c in rows
        ]

    async def save_corridor(self, admin_id: str, corridor_id: Optional[str], values: Dict[str, Any]) -> Dict[str, Any]:
        from backend.domain.models import ServiceAreaCorridor

        corridor = await self.db.get(ServiceAreaCorridor, corridor_id) if corridor_id else None
        if corridor_id and not corridor:
            raise HTTPException(404, "Service-area corridor not found.")

        orig_zone_id = (values.get("origin_zone_id") or (corridor.origin_zone_id if corridor else None))
        dest_zone_id = (values.get("destination_zone_id") or (corridor.destination_zone_id if corridor else None))
        orig_city = (values.get("origin_city_code") or (corridor.origin_city_code if corridor else None))
        dest_city = (values.get("destination_city_code") or (corridor.destination_city_code if corridor else None))

        if orig_zone_id:
            orig_zone = await self.db.get(GeofenceZone, orig_zone_id)
            if not orig_zone or orig_zone.zone_type != "SERVICE_AREA":
                raise HTTPException(404, "Origin SERVICE_AREA zone not found.")
            if not orig_city and orig_zone.city_code:
                orig_city = orig_zone.city_code.strip().upper()
        if dest_zone_id:
            dest_zone = await self.db.get(GeofenceZone, dest_zone_id)
            if not dest_zone or dest_zone.zone_type != "SERVICE_AREA":
                raise HTTPException(404, "Destination SERVICE_AREA zone not found.")
            if not dest_city and dest_zone.city_code:
                dest_city = dest_zone.city_code.strip().upper()

        if not (orig_zone_id or orig_city):
            raise HTTPException(422, "Corridor requires origin_zone_id or origin_city_code.")

        corridor_type = str(values.get("corridor_type") or (corridor.corridor_type if corridor else "CROSS_AREA")).strip().upper()
        if corridor_type not in {"CROSS_AREA", "INTER_CITY", "INTER_STATE", "EXPANSION_DROP"}:
            raise HTTPException(422, "corridor_type must be CROSS_AREA, INTER_CITY, INTER_STATE, or EXPANSION_DROP.")

        surcharge_cents = values.get("inter_area_surcharge_cents")
        if surcharge_cents is None and values.get("inter_area_surcharge_rupees") is not None:
            surcharge_cents = int(round(float(values["inter_area_surcharge_rupees"]) * 100))

        if corridor is None:
            corridor = ServiceAreaCorridor(
                name=values["name"].strip(),
                corridor_type=corridor_type,
                origin_zone_id=orig_zone_id,
                destination_zone_id=dest_zone_id,
                origin_city_code=orig_city.strip().upper() if orig_city else None,
                destination_city_code=dest_city.strip().upper() if dest_city else None,
                is_bidirectional=bool(values.get("is_bidirectional", True)),
                allow_inactive_destination=bool(values.get("allow_inactive_destination", False)),
                max_distance_km=values.get("max_distance_km"),
                inter_area_surcharge_cents=int(surcharge_cents or 0),
                fare_multiplier=float(values.get("fare_multiplier") or 1.0),
                per_km_override_cents=values.get("per_km_override_cents"),
                is_active=bool(values.get("is_active", True)),
                created_by=admin_id,
            )
            self.db.add(corridor)
        else:
            if "name" in values and values["name"] is not None:
                corridor.name = values["name"].strip()
            corridor.corridor_type = corridor_type
            if "origin_zone_id" in values:
                corridor.origin_zone_id = orig_zone_id
            if "destination_zone_id" in values:
                corridor.destination_zone_id = dest_zone_id
            if orig_city:
                corridor.origin_city_code = orig_city.strip().upper()
            if dest_city:
                corridor.destination_city_code = dest_city.strip().upper()
            for attr in ("is_bidirectional", "allow_inactive_destination", "max_distance_km", "fare_multiplier", "per_km_override_cents", "is_active"):
                if attr in values and values[attr] is not None:
                    setattr(corridor, attr, values[attr])
            if surcharge_cents is not None:
                corridor.inter_area_surcharge_cents = int(surcharge_cents)

        await self.db.flush()
        self.audit(admin_id, "SERVICE_AREA_CORRIDOR_SAVED", "service_area_corridors", corridor.id, {
            "name": corridor.name,
            "corridor_type": corridor.corridor_type,
            "origin_zone_id": corridor.origin_zone_id,
            "destination_zone_id": corridor.destination_zone_id,
            "is_active": corridor.is_active,
        })
        await self.db.commit()
        return {
            "id": corridor.id,
            "name": corridor.name,
            "corridor_type": corridor.corridor_type,
            "origin_zone_id": corridor.origin_zone_id,
            "destination_zone_id": corridor.destination_zone_id,
            "origin_city_code": corridor.origin_city_code,
            "destination_city_code": corridor.destination_city_code,
            "is_bidirectional": bool(corridor.is_bidirectional),
            "allow_inactive_destination": bool(corridor.allow_inactive_destination),
            "max_distance_km": corridor.max_distance_km,
            "inter_area_surcharge_cents": corridor.inter_area_surcharge_cents,
            "fare_multiplier": corridor.fare_multiplier,
            "per_km_override_cents": corridor.per_km_override_cents,
            "is_active": bool(corridor.is_active),
        }

    async def delete_corridor(self, admin_id: str, corridor_id: str) -> Dict[str, Any]:
        from backend.domain.models import ServiceAreaCorridor

        corridor = await self.db.get(ServiceAreaCorridor, corridor_id)
        if not corridor:
            raise HTTPException(404, "Service-area corridor not found.")
        corridor.is_active = False
        self.audit(admin_id, "SERVICE_AREA_CORRIDOR_DEACTIVATED", "service_area_corridors", corridor.id, {"name": corridor.name})
        await self.db.commit()
        return {"id": corridor.id, "is_active": False, "status": "DEACTIVATED"}

    async def coverage_monitor(self, min_online_drivers: int = 2) -> Dict[str, Any]:
        """Monitor live approved driver density and identify service areas with insufficient supply."""
        from backend.domain.models import DriverAvailability, DriverServiceAreaAssignment, DriverServiceAreaRequest
        heartbeat_freshness_seconds = 120
        heartbeat_cutoff = datetime.now(timezone.utc) - timedelta(seconds=heartbeat_freshness_seconds)

        # The monitor never displays polygon geometry. Project only its dashboard fields:
        # loading full GeoJSON district boundaries here adds a large payload the panel never uses.
        zones = (await self.db.execute(
            select(
                GeofenceZone.id,
                GeofenceZone.name,
                GeofenceZone.city_code,
                GeofenceZone.state_code,
                GeofenceZone.is_active,
                GeofenceZone.max_trip_distance_km,
                GeofenceZone.outside_destination_policy,
            )
            .where(GeofenceZone.zone_type == "SERVICE_AREA")
            .order_by(GeofenceZone.name.asc())
        )).all()
        service_area_ids = [zone.id for zone in zones]

        # Restrict the driver aggregations to the service areas included in this response.
        if service_area_ids:
            assigned_rows = (await self.db.execute(
                select(
                    DriverServiceAreaAssignment.service_area_id,
                    func.count(func.distinct(DriverServiceAreaAssignment.driver_id)),
                )
                .join(DriverProfile, DriverProfile.id == DriverServiceAreaAssignment.driver_id)
                .join(User, User.id == DriverProfile.user_id)
                .where(
                    DriverServiceAreaAssignment.is_active.is_(True),
                    DriverProfile.approval_status == "APPROVED",
                    User.is_active.is_(True),
                    DriverServiceAreaAssignment.service_area_id.in_(service_area_ids),
                )
                .group_by(DriverServiceAreaAssignment.service_area_id)
            )).all()
            # This is a live supply indicator, not the final dispatch decision:
            # the dispatcher still verifies Redis/H3 freshness, GPS, safety,
            # vehicle category and polygon inclusion before sending an offer.
            online_rows = (await self.db.execute(
                select(
                    DriverServiceAreaAssignment.service_area_id,
                    func.count(func.distinct(DriverServiceAreaAssignment.driver_id)),
                )
                .join(DriverProfile, DriverProfile.id == DriverServiceAreaAssignment.driver_id)
                .join(User, User.id == DriverProfile.user_id)
                .join(DriverAvailability, DriverAvailability.driver_id == DriverProfile.id)
                .where(
                    DriverServiceAreaAssignment.is_active.is_(True),
                    DriverProfile.approval_status == "APPROVED",
                    User.is_active.is_(True),
                    DriverAvailability.is_online.is_(True),
                    DriverAvailability.is_busy.is_(False),
                    DriverAvailability.last_heartbeat >= heartbeat_cutoff,
                    DriverServiceAreaAssignment.service_area_id.in_(service_area_ids),
                )
                .group_by(DriverServiceAreaAssignment.service_area_id)
            )).all()
        else:
            assigned_rows = []
            online_rows = []

        assigned_map = {sa_id: int(cnt) for sa_id, cnt in assigned_rows}
        online_map = {sa_id: int(cnt) for sa_id, cnt in online_rows}

        req_rows = (await self.db.execute(
            select(DriverServiceAreaRequest.state_name, DriverServiceAreaRequest.district_name, func.count(DriverServiceAreaRequest.id))
            .where(DriverServiceAreaRequest.status == "PENDING")
            .group_by(DriverServiceAreaRequest.state_name, DriverServiceAreaRequest.district_name)
        )).all()

        pending_reg_rows = (await self.db.execute(
            select(DriverProfile.state_code, DriverProfile.state_name, DriverProfile.city_name, func.count(DriverProfile.id))
            .where(DriverProfile.approval_status == "PENDING")
            .group_by(DriverProfile.state_code, DriverProfile.state_name, DriverProfile.city_name)
        )).all()

        areas_report = []
        insufficient_areas = []
        for zone in zones:
            approved_count = assigned_map.get(zone.id, 0)
            online_count = online_map.get(zone.id, 0)
            low_supply = bool(zone.is_active and online_count < min_online_drivers)
            entry = {
                "service_area_id": zone.id,
                "name": zone.name,
                "city_code": zone.city_code,
                "state_code": zone.state_code,
                "is_active": bool(zone.is_active),
                "approved_driver_count": approved_count,
                "online_driver_count": online_count,
                "insufficient_supply": low_supply,
                "max_trip_distance_km": float(zone.max_trip_distance_km or 50.0),
                "outside_destination_policy": zone.outside_destination_policy or "DENY",
            }
            areas_report.append(entry)
            if low_supply:
                insufficient_areas.append(entry)

        return {
            "service_areas": areas_report,
            "online_driver_freshness_seconds": heartbeat_freshness_seconds,
            "insufficient_supply_areas": insufficient_areas,
            "insufficient_supply_count": len(insufficient_areas),
            "pending_area_requests_by_district": [
                {"state_name": s, "district_name": d, "pending_count": int(cnt)}
                for s, d, cnt in req_rows
            ],
            "pending_driver_registrations_by_region": [
                {"state_code": sc, "state_name": sn, "city_name": cn, "pending_count": int(cnt)}
                for sc, sn, cn, cnt in pending_reg_rows
            ],
        }

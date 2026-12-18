from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select

from backend.api.deps import _ADMIN_PERMISSION_PATHS, get_current_super_admin
from backend.api.routes.admin import (
    CommissionReviewerAccessPayload,
    CommissionRulePayload,
    create_commission_rule,
    get_commission_management_access,
    list_commission_reviewers,
    update_commission_reviewer_access,
)
from backend.domain.models.extended_models import AdministrativeAuditLog, CommissionRule
from backend.domain.models.models import AdminRole, AdminUserRole, User, VehicleCategory
from backend.application.services.admin_finance_support_service import AdminFinanceSupportService


def _admin(label: str) -> User:
    suffix = uuid.uuid4().hex[:10]
    return User(
        id=str(uuid.uuid4()),
        phone_number=f"+91{uuid.uuid4().int % 10**10:010d}",
        email=f"{label}-{suffix}@example.test",
        full_name=f"{label} Admin",
        role="admin",
        is_active=True,
    )


@pytest.mark.asyncio
async def test_commission_management_is_superadmin_controlled_and_role_scoped(db_session):
    superadmin = _admin("Super")
    reviewer = _admin("Reviewer")
    super_role = AdminRole(name=f"Super role {uuid.uuid4().hex[:8]}", is_superuser=True)
    kyc_role = AdminRole(name=f"KYC role {uuid.uuid4().hex[:8]}", is_superuser=False)
    commission_role = AdminRole(name="Commission Reviewer", description="Commission read and review only", is_superuser=False)
    db_session.add_all([superadmin, reviewer, super_role, kyc_role, commission_role])
    await db_session.flush()
    db_session.add_all([
        AdminUserRole(user_id=superadmin.id, role_id=super_role.id),
        AdminUserRole(user_id=reviewer.id, role_id=kyc_role.id),
    ])
    await db_session.flush()

    assert await get_current_super_admin(user=superadmin, db=db_session) is superadmin
    with pytest.raises(HTTPException) as denied:
        await get_current_super_admin(user=reviewer, db=db_session)
    assert denied.value.status_code == 403

    category = VehicleCategory(
        id=str(uuid.uuid4()),
        code=f"TEST_{uuid.uuid4().hex[:6].upper()}",
        name="Test E-Rickshaw",
        is_active=True,
    )
    db_session.add(category)
    await db_session.flush()

    access = await get_commission_management_access(superadmin, db_session)
    assert access["can_manage"] is True
    assert access["can_review"] is True
    assert any(item["id"] == category.id for item in access["categories"])

    granted = await update_commission_reviewer_access(
        reviewer.id,
        CommissionReviewerAccessPayload(enabled=True),
        superadmin,
        db_session,
    )
    assert granted["is_commission_reviewer"] is True
    assignments = (
        await db_session.execute(
            select(AdminRole.name)
            .join(AdminUserRole, AdminUserRole.role_id == AdminRole.id)
            .where(AdminUserRole.user_id == reviewer.id)
        )
    ).scalars().all()
    assert set(assignments) == {kyc_role.name, commission_role.name}

    candidates = await list_commission_reviewers(superadmin, db_session)
    reviewer_row = next(item for item in candidates if item["user_id"] == reviewer.id)
    assert reviewer_row["is_commission_reviewer"] is True

    revoked = await update_commission_reviewer_access(
        reviewer.id,
        CommissionReviewerAccessPayload(enabled=False),
        superadmin,
        db_session,
    )
    assert revoked["is_commission_reviewer"] is False
    assignments_after_revoke = (
        await db_session.execute(
            select(AdminRole.name)
            .join(AdminUserRole, AdminUserRole.role_id == AdminRole.id)
            .where(AdminUserRole.user_id == reviewer.id)
        )
    ).scalars().all()
    assert assignments_after_revoke == [kyc_role.name]

    audit_rows = (
        await db_session.execute(
            select(AdministrativeAuditLog).where(
                AdministrativeAuditLog.action.in_([
                    "COMMISSION_REVIEWER_ACCESS_GRANTED",
                    "COMMISSION_REVIEWER_ACCESS_REVOKED",
                ])
            )
        )
    ).scalars().all()
    assert len(audit_rows) == 2


@pytest.mark.asyncio
async def test_superadmin_creates_category_specific_draft_and_rejects_inactive_category(db_session):
    superadmin = _admin("CommissionOwner")
    super_role = AdminRole(name=f"Super role {uuid.uuid4().hex[:8]}", is_superuser=True)
    category = VehicleCategory(
        id=str(uuid.uuid4()),
        code=f"ERICK_{uuid.uuid4().hex[:6].upper()}",
        name="Standard E-Rickshaw",
        is_active=True,
    )
    inactive = VehicleCategory(
        id=str(uuid.uuid4()),
        code=f"INACTIVE_{uuid.uuid4().hex[:6].upper()}",
        name="Inactive Category",
        is_active=False,
    )
    db_session.add_all([superadmin, super_role, category, inactive])
    await db_session.flush()
    db_session.add(AdminUserRole(user_id=superadmin.id, role_id=super_role.id))
    await db_session.flush()

    payload = CommissionRulePayload(
        rule_name="Standard E-Rickshaw platform commission",
        category_id=category.id,
        commission_percentage=17.5,
        reason="Category-level commercial rate for the standard vehicle segment.",
    )
    response = await create_commission_rule(payload, superadmin, db_session)
    assert response["status"] == "PENDING_APPROVAL"
    assert response["category_id"] == category.id
    assert response["commission_percentage"] == 17.5

    draft = await db_session.get(CommissionRule, response["rule_id"])
    assert draft is not None
    assert draft.category_id == category.id
    assert draft.platform_commission_percentage == 17.5
    assert draft.is_active is False
    assert draft.approval_status == "PENDING"

    with pytest.raises(HTTPException) as inactive_error:
        await create_commission_rule(
            CommissionRulePayload(
                rule_name="Inactive category rate",
                category_id=inactive.id,
                commission_percentage=12.0,
                reason="This inactive category cannot receive a new commission rate.",
            ),
            superadmin,
            db_session,
        )
    assert inactive_error.value.status_code == 404

    with pytest.raises(ValidationError):
        CommissionRulePayload.model_validate({
            "rule_name": "Missing category",
            "category_id": None,
            "commission_percentage": 10,
            "reason": "A category is required for every new rate.",
        })


def test_commission_rbac_routes_are_registered_and_review_is_not_superadmin_only():
    assert _ADMIN_PERMISSION_PATHS[("GET", "/admin/commissions")] == "admin.finance.commissions.review"
    assert _ADMIN_PERMISSION_PATHS[("GET", "/admin/commissions/access")] == "admin.finance.commissions.review"
    assert _ADMIN_PERMISSION_PATHS[("POST", "/admin/commissions/{rule_id}/review")] == "admin.finance.commissions.review"
    assert _ADMIN_PERMISSION_PATHS[("GET", "/admin/commissions/reviewers")] == "admin.finance.commissions.manage"
    assert _ADMIN_PERMISSION_PATHS[("PUT", "/admin/commissions/reviewers/{user_id}")] == "admin.finance.commissions.manage"
    assert _ADMIN_PERMISSION_PATHS[("POST", "/admin/commissions")] == "admin.finance.commissions.manage"


@pytest.mark.asyncio
async def test_category_commission_versions_are_isolated(db_session):
    owner = _admin("RateOwner")
    reviewer = _admin("RateReviewer")
    category_a = VehicleCategory(
        code=f"CAT_A_{uuid.uuid4().hex[:6].upper()}",
        name="Standard E-Rickshaw",
        is_active=True,
    )
    category_b = VehicleCategory(
        code=f"CAT_B_{uuid.uuid4().hex[:6].upper()}",
        name="Shared E-Rickshaw",
        is_active=True,
    )
    db_session.add_all([owner, reviewer, category_a, category_b])
    await db_session.flush()
    service = AdminFinanceSupportService(db_session)

    draft_a1 = await service.create_commission_draft(
        owner.id, category_a.id, 12.5, None,
        "Initial Standard E-Rickshaw commission rate."
    )
    draft_b1 = await service.create_commission_draft(
        owner.id, category_b.id, 8.0, None,
        "Initial Shared E-Rickshaw commission rate."
    )
    await service.approve_commission_rule(reviewer.id, draft_a1["id"], True, "Reviewed Standard rate.")
    await service.approve_commission_rule(reviewer.id, draft_b1["id"], True, "Reviewed Shared rate.")

    draft_a2 = await service.create_commission_draft(
        owner.id, category_a.id, 14.0, None,
        "Revised Standard E-Rickshaw commission rate."
    )
    await service.approve_commission_rule(reviewer.id, draft_a2["id"], True, "Reviewed revised Standard rate.")

    versions = await service.commission_rules()
    active_by_category = {
        item["category_id"]: item
        for item in versions
        if item["is_active"] and item["approval_status"] == "ACTIVE"
    }
    assert active_by_category[category_a.id]["commission_percent"] == 14.0
    assert active_by_category[category_b.id]["commission_percent"] == 8.0
    assert active_by_category[category_a.id]["version"] == 2
    assert active_by_category[category_b.id]["version"] == 1


def test_admin_panel_uses_category_specific_rates_and_separate_reviewer_access():
    from backend.tests.admin_assets import read_admin_bundle_source

    html = read_admin_bundle_source()
    migration = (Path(__file__).parents[3] / "database" / "migrations" / "versions" / "20261215_01_commission_reviewer_role.py").read_text(encoding="utf-8")
    form_start = html.index("async function submitNewCommissionRule")
    form_end = html.index("// =========================================================================", form_start)
    submit_handler = html[form_start:form_end]

    assert 'id="new-commission-category"' in html
    assert 'id="commission-active-rates-body"' in html
    assert 'id="commission-reviewers-table-body"' in html
    assert 'max="100"' in html
    assert "category_id: category.id" in submit_handler
    assert "category_id: null" not in submit_handler
    assert "get_current_super_admin" in submit_handler or "can_manage" in submit_handler
    assert 'admin.finance.commissions.review' in migration
    assert 'admin.finance.commissions.manage' not in migration


@pytest.mark.asyncio
async def test_commission_draft_fails_closed_when_storage_is_unavailable(db_session, monkeypatch):
    from backend.application.services import admin_finance_support_service

    monkeypatch.setattr(admin_finance_support_service.CommissionRule, "__table__", None)
    service = AdminFinanceSupportService(db_session)
    with pytest.raises(HTTPException) as unavailable:
        await service.create_commission_draft(
            str(uuid.uuid4()),
            str(uuid.uuid4()),
            10.0,
            None,
            "Fail closed if commission storage cannot be accessed.",
        )
    assert unavailable.value.status_code == 503
    assert "no draft was created" in unavailable.value.detail



def test_commission_api_routes_are_registered():
    from backend.main import app

    paths = app.openapi()["paths"]
    expected = {
        "/api/v1/admin/commissions/access": {"get"},
        "/api/v1/admin/commissions/reviewers": {"get"},
        "/api/v1/admin/commissions/reviewers/{user_id}": {"put"},
        "/api/v1/admin/commissions": {"get", "post"},
        "/api/v1/admin/commissions/{rule_id}/review": {"post"},
    }
    for path, methods in expected.items():
        assert methods.issubset(paths[path].keys())


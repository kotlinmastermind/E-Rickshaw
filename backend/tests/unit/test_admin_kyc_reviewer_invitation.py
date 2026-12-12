import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from backend.main import app
from backend.api.deps import get_current_admin, _ADMIN_PERMISSION_PATHS
from backend.domain.models import AdminInvitation, AdminPermission, AdminRole, AdminRolePermission, AdminUserRole, User
from backend.infrastructure.security.crypto import verify_password
from backend.application.services.user_governance_service import UserGovernanceService
from backend.core.config import settings


@pytest.mark.asyncio
async def test_superadmin_invites_kyc_reviewer_and_invitation_is_single_use(db_session, monkeypatch):
    suffix = uuid.uuid4().hex[:10]
    superadmin = User(
        phone_number=f"+9199{suffix[:8]}", email=f"root-{suffix}@example.test",
        full_name="Test Super Admin", role="admin", is_active=True, mfa_enabled=True,
    )
    super_role = AdminRole(name=f"Test Root {suffix}", description="test", is_superuser=True)
    db_session.add_all([superadmin, super_role])
    await db_session.flush()
    db_session.add(AdminUserRole(user_id=superadmin.id, role_id=super_role.id))
    reviewer_role = AdminRole(name="KYC Reviewer", description="least privilege", is_superuser=False)
    db_session.add(reviewer_role)
    await db_session.flush()
    permissions = [
        AdminPermission(permission_key="admin.drivers.read", description="read drivers", category="Drivers"),
        AdminPermission(permission_key="admin.drivers.documents", description="review documents", category="Drivers"),
        AdminPermission(permission_key="admin.drivers.safety_review", description="review safety", category="Drivers"),
    ]
    db_session.add_all(permissions)
    await db_session.flush()
    db_session.add_all([AdminRolePermission(role_id=reviewer_role.id, permission_id=permission.id) for permission in permissions])
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        app.dependency_overrides[get_current_admin] = lambda: superadmin
        try:
            created = await client.post(
                "/api/v1/admin/admin-invitations",
                json={"full_name": "Raushan Kumar", "email": f"raushan-{suffix}@example.test", "phone_number": "7562084180"},
            )
            assert created.status_code == 201, created.text
            data = created.json()
            token = data["invitation_token"]
            assert data["role"] == "KYC Reviewer"

            pending = (await db_session.execute(select(User).where(User.email == f"raushan-{suffix}@example.test"))).scalar_one()
            assert pending.is_active is False
            assert pending.password_hash is None
            assigned = (await db_session.execute(select(AdminRole).join(AdminUserRole, AdminUserRole.role_id == AdminRole.id).where(AdminUserRole.user_id == pending.id))).scalar_one()
            assert assigned.name == "KYC Reviewer"

            accepted = await client.post(
                "/api/v1/auth/admin/invitations/accept",
                json={"invitation_token": token, "new_password": "Strong-Private-Password-2026!"},
            )
            assert accepted.status_code == 200, accepted.text
            await db_session.refresh(pending)
            invitation = (await db_session.execute(select(AdminInvitation).where(AdminInvitation.user_id == pending.id))).scalar_one()
            assert pending.is_active is True
            assert verify_password("Strong-Private-Password-2026!", pending.password_hash)
            assert invitation.accepted_at is not None
            monkeypatch.setattr(settings, "ENVIRONMENT", "production")
            login = await UserGovernanceService(db_session).login_with_password(
                email=pending.email, password="Strong-Private-Password-2026!", require_admin=True
            )
            assert login["mfa_setup_required"] is True

            replay = await client.post(
                "/api/v1/auth/admin/invitations/accept",
                json={"invitation_token": token, "new_password": "Another-Strong-Password-2026!"},
            )
            assert replay.status_code == 400
        finally:
            app.dependency_overrides.pop(get_current_admin, None)


def test_kyc_reviewer_route_permissions_are_separate_from_driver_approval_and_revocation():
    assert _ADMIN_PERMISSION_PATHS[("GET", "/admin/drivers/{driver_id}/safety-review")] == "admin.drivers.safety_review"
    assert _ADMIN_PERMISSION_PATHS[("GET", "/admin/drivers/{driver_id}/safety-verifications")] == "admin.drivers.safety_review"
    assert _ADMIN_PERMISSION_PATHS[("POST", "/admin/drivers/{driver_id}/safety-verifications")] == "admin.drivers.safety_review"
    assert _ADMIN_PERMISSION_PATHS[("PUT", "/admin/driver-safety-verifications/{verification_id}/review")] == "admin.drivers.safety_review"
    assert _ADMIN_PERMISSION_PATHS[("PUT", "/admin/driver-safety-verifications/{verification_id}/revoke")] == "admin.drivers.approve"
    assert _ADMIN_PERMISSION_PATHS[("PUT", "/admin/drivers/{driver_id}/approval")] == "admin.drivers.approve"
    assert _ADMIN_PERMISSION_PATHS[("PUT", "/drivers/vehicle-inspections/admin/{inspection_id}/review")] == "admin.drivers.approve"


@pytest.mark.asyncio
async def test_kyc_reviewer_cannot_invite_another_admin(db_session):
    reviewer = User(
        phone_number=f"+9188{uuid.uuid4().hex[:8]}", email=f"reviewer-{uuid.uuid4().hex[:8]}@example.test",
        full_name="KYC Reviewer", role="admin", is_active=True, mfa_enabled=True,
    )
    role = AdminRole(name=f"KYC Only {uuid.uuid4().hex[:8]}", description="least privilege", is_superuser=False)
    db_session.add_all([reviewer, role])
    await db_session.flush()
    db_session.add(AdminUserRole(user_id=reviewer.id, role_id=role.id))
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        app.dependency_overrides[get_current_admin] = lambda: reviewer
        try:
            response = await client.post(
                "/api/v1/admin/admin-invitations",
                json={"full_name": "Unauthorized", "email": "not-authorized@example.test", "phone_number": "9876543210"},
            )
            assert response.status_code == 403
            assert "Super Administrator" in response.text
        finally:
            app.dependency_overrides.pop(get_current_admin, None)

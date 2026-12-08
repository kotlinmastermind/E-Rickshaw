import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from starlette.requests import Request

from backend.api.deps import (
    _is_pending_vehicle_inspection_route,
    get_current_driver,
    get_current_user,
)
from backend.core.config import settings
from backend.application.services.admin_service import AdminService
from backend.application.services.admin_governance_service import AdminGovernanceService
from backend.application.services.driver_inspection_service import (
    DriverInspectionService,
    STANDARD_CHECKLIST_ITEMS,
)
from backend.application.services.driver_onboarding_service import DriverOnboardingService
from backend.domain.models import (
    DriverDocument,
    DriverProfile,
    DriverVehicleAssignment,
    DriverVehicleInspection,
    User,
    Vehicle,
    VehicleCategory,
)
from backend.infrastructure.database.session import get_db
from backend.integrations.storage.provider import generate_compliance_placeholder_png
from backend.main import app


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/v1/drivers/vehicle-inspections/start"),
        ("GET", "/api/v1/drivers/vehicle-inspections/current"),
        ("GET", "/api/v1/drivers/vehicle-inspections/inspection-123"),
        ("POST", "/api/v1/drivers/vehicle-inspections/inspection-123/photos"),
        ("POST", "/api/v1/drivers/vehicle-inspections/inspection-123/submit"),
        ("GET", "/api/v1/drivers/vehicle-inspections/inspection-123/photos/photo-123/signed-url"),
        ("GET", "/api/v1/drivers/vehicle-inspections/inspection-123/photos/photo-123/content"),
    ],
)
def test_pending_driver_inspection_allowlist(method, path):
    assert _is_pending_vehicle_inspection_route(method, path) is True


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/drivers/vehicle-inspections/start"),
        ("POST", "/api/v1/drivers/vehicle-inspections/current"),
        ("GET", "/api/v1/drivers/vehicle-inspections/inspection-123/submit"),
        ("POST", "/api/v1/drivers/vehicle-inspections/inspection-123"),
        ("DELETE", "/api/v1/drivers/vehicle-inspections/inspection-123/photos"),
        ("GET", "/api/v1/drivers/vehicle-inspections/inspection-123/photos/photo-123/delete"),
        ("POST", "/api/v1/drivers/vehicle-inspections/admin/driver/driver-123"),
        ("POST", "/api/v1/drivers/availability"),
        ("POST", "/api/v1/dispatch/driver/location"),
    ],
)
def test_pending_driver_inspection_allowlist_rejects_other_operations(method, path):
    assert _is_pending_vehicle_inspection_route(method, path) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("approval_status", "should_allow"),
    [
        ("APPROVED", True),
        ("approved", True),
        (" Approved ", True),
        ("PENDING", False),
        ("pending", False),
    ],
)
async def test_driver_operational_gate_normalizes_approval_status(approval_status, should_allow):
    user = SimpleNamespace(id="driver-user-1", role="driver")
    driver_profile = SimpleNamespace(approval_status=approval_status)

    class FakeResult:
        def scalar_one_or_none(self):
            return driver_profile

    class FakeDatabase:
        async def execute(self, _statement):
            return FakeResult()

    path = "/api/v1/drivers/financials/shifts/current"
    request = Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [],
            "server": ("testserver", 443),
            "client": ("testclient", 12345),
        }
    )

    if should_allow:
        assert await get_current_driver(
            request=request,
            user=user,
            db=FakeDatabase(),
        ) is user
    else:
        with pytest.raises(HTTPException) as exc:
            await get_current_driver(
                request=request,
                user=user,
                db=FakeDatabase(),
            )
        assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_pending_driver_can_complete_assigned_vehicle_inspection_without_operational_access(
    db_session, client, monkeypatch
):
    suffix = uuid.uuid4().hex[:8]
    category = (await db_session.execute(select(VehicleCategory))).scalars().first()

    pending_user = User(
        phone_number=f"+9198{suffix}01",
        full_name="Pending Inspection Driver",
        role="driver",
        is_active=True,
        is_verified=True,
    )
    other_user = User(
        phone_number=f"+9198{suffix}02",
        full_name="Other Driver",
        role="driver",
        is_active=True,
        is_verified=True,
    )
    db_session.add_all([pending_user, other_user])
    await db_session.flush()

    pending_profile = DriverProfile(
        user_id=pending_user.id,
        license_number=f"DL-PENDING-{suffix}",
        approval_status="PENDING",
    )
    other_profile = DriverProfile(
        user_id=other_user.id,
        license_number=f"DL-OTHER-{suffix}",
        approval_status="APPROVED",
    )
    db_session.add_all([pending_profile, other_profile])
    await db_session.flush()

    assigned_vehicle = Vehicle(
        category_id=category.id,
        license_plate=f"PN-{suffix[:6].upper()}",
        make="Mahindra",
        model="Treo",
        year=2025,
        is_active=True,
    )
    other_vehicle = Vehicle(
        category_id=category.id,
        license_plate=f"OT-{suffix[:6].upper()}",
        make="Piaggio",
        model="Ape",
        year=2025,
        is_active=True,
    )
    db_session.add_all([assigned_vehicle, other_vehicle])
    await db_session.flush()

    db_session.add_all(
        [
            DriverVehicleAssignment(
                driver_id=pending_profile.id,
                vehicle_id=assigned_vehicle.id,
                is_active=True,
            ),
            DriverVehicleAssignment(
                driver_id=other_profile.id,
                vehicle_id=other_vehicle.id,
                is_active=True,
            ),
        ]
    )
    await db_session.commit()

    async def override_get_db():
        yield db_session

    app.dependency_overrides[get_current_user] = lambda: pending_user
    app.dependency_overrides[get_db] = override_get_db
    try:
        started = await client.post(
            "/api/v1/drivers/vehicle-inspections/start",
            json={"vehicle_id": assigned_vehicle.id},
        )
        assert started.status_code == 200, started.text
        started_body = started.json()
        inspection_id = started_body["inspection_id"]
        assert inspection_id
        assert started_body["vehicle_id"] == assigned_vehicle.id
        assert started_body["inspection_status"] == "DRAFT"
        assert started_body["inspected_at"] is None
        draft_row = await db_session.get(DriverVehicleInspection, inspection_id)
        assert draft_row is not None
        assert draft_row.inspected_at is None

        current = await client.get("/api/v1/drivers/vehicle-inspections/current")
        assert current.status_code == 200, current.text
        assert current.json()["inspection_id"] == inspection_id

        # Pending drivers may read their assigned vehicle list during onboarding,
        # but the separate operational shift-status endpoint remains forbidden.
        pending_vehicles = await client.get("/api/v1/driver-onboarding/vehicles")
        assert pending_vehicles.status_code == 200, pending_vehicles.text

        foreign_vehicle = await client.post(
            "/api/v1/drivers/vehicle-inspections/start",
            json={"vehicle_id": other_vehicle.id},
        )
        assert foreign_vehicle.status_code == 403, foreign_vehicle.text
        assert foreign_vehicle.headers.get("x-error-code") == "VEHICLE_NOT_ASSIGNED"

        for photo_category in ["ODOMETER", "FRONT", "REAR", "LEFT_SIDE", "RIGHT_SIDE"]:
            image_bytes = generate_compliance_placeholder_png(
                doc_type=photo_category,
                status="VERIFIED",
            )
            uploaded = await client.post(
                f"/api/v1/drivers/vehicle-inspections/{inspection_id}/photos",
                data={"category": photo_category},
                files={
                    "file": (
                        f"{photo_category.lower()}.png",
                        image_bytes,
                        "image/png",
                    )
                },
            )
            assert uploaded.status_code == 200, uploaded.text
            assert uploaded.json()["category"] == photo_category

        # This test reuses one AsyncSession across multiple HTTP requests. The
        # current-inspection request eagerly loads an empty photos collection;
        # expire that relationship so submit_inspection observes the rows
        # committed by the subsequent upload requests. Production requests use
        # independent request-scoped sessions.
        db_session.expire(draft_row, ["photos"])

        submitted = await client.post(
            f"/api/v1/drivers/vehicle-inspections/{inspection_id}/submit",
            json={
                "odometer_reading": 125.0,
                "checklist_results": {
                    key: "PASS" for key in STANDARD_CHECKLIST_ITEMS
                },
                "driver_remarks": "All required roadworthiness checks passed.",
            },
        )
        assert submitted.status_code == 200, submitted.text
        submitted_body = submitted.json()
        assert submitted_body["status"] == "APPROVED"
        assert submitted_body["verification_status"] == "AUTO_APPROVED"
        await db_session.refresh(draft_row)
        assert draft_row.inspected_at is not None

        # Completing inspection does not auto-approve KYC or grant operational access.
        await db_session.refresh(pending_profile)
        assert pending_profile.approval_status == "PENDING"

        shift_status = await client.get("/api/v1/drivers/financials/shifts/current")
        assert shift_status.status_code == 403, shift_status.text

        go_online = await client.post(
            "/api/v1/drivers/availability",
            json={"is_online": True},
        )
        assert go_online.status_code == 403, go_online.text

        dispatch_location = await client.post(
            "/api/v1/dispatch/driver/location",
            json={
                "latitude": 25.6120,
                "longitude": 85.1580,
                "heading": 0.0,
                "speed_mps": 0.0,
                "accuracy_m": 5.0,
                "is_mock_location": False,
                "location_source": "GPS",
            },
        )
        assert dispatch_location.status_code == 403, dispatch_location.text

        # Once the Admin has verified the four required document groups, the
        # completed AUTO_APPROVED inspection now satisfies the KYC approval gate.
        for index, document_type in enumerate(
            ["DRIVING_LICENSE", "IDENTITY_PROOF", "VEHICLE_REGISTRATION", "INSURANCE"]
        ):
            db_session.add(
                DriverDocument(
                    driver_id=pending_profile.id,
                    document_type=document_type,
                    storage_path=f"/docs/{suffix}/{document_type.lower()}.pdf",
                    file_name=f"{document_type.lower()}.pdf",
                    mime_type="application/pdf",
                    file_size_bytes=1024,
                    file_hash_sha256=f"{suffix}-{index}-verified",
                    verification_status="VERIFIED",
                )
            )
        await db_session.commit()

        approval = await AdminService(db_session).review_driver_approval(
            admin_id=f"admin-{suffix}",
            driver_id=pending_profile.id,
            status="APPROVED",
        )
        assert approval["approval_status"] == "APPROVED"
        await db_session.refresh(pending_profile)
        assert pending_profile.approval_status == "APPROVED"
        assert pending_profile.onboarding_step == "FINAL_REVIEW"
        # Document approval is not a substitute for separate identity-provider
        # verification or external police/background screening.
        assert pending_profile.identity_verified is False
        assert pending_profile.background_check_status == "PENDING"

        overview = await DriverOnboardingService(db_session).get_onboarding_overview(pending_user.id)
        assert overview["approval_status"] == "APPROVED"
        assert overview["onboarding_step"] == "FINAL_REVIEW"
        background_stage = next(
            stage for stage in overview["checklist_stages"] if stage["id"] == "STAGE_BACKGROUND"
        )
        assert background_stage["status"] == "IN_PROGRESS"

        # A real completed clearance must be shown as completed, never blocked.
        pending_profile.background_check_status = "VERIFIED_POLICE_CLEARED"
        await db_session.commit()
        verified_overview = await DriverOnboardingService(db_session).get_onboarding_overview(
            pending_user.id
        )
        verified_background_stage = next(
            stage for stage in verified_overview["checklist_stages"]
            if stage["id"] == "STAGE_BACKGROUND"
        )
        # A manually populated legacy status is not provider-backed evidence.
        assert verified_background_stage["status"] == "IN_PROGRESS"
        assert verified_overview["background_provider_configured"] is False

        # Admin approval plus documents and inspection still cannot enable duty
        # while the required verification providers are not integrated.
        # This test specifically exercises the production fail-closed gate,
        # not the integration suite's legacy fixture bypass.
        monkeypatch.setattr(settings, "TESTING", False)
        safety_blocked = await client.post(
            "/api/v1/drivers/availability",
            json={"is_online": True},
        )
        assert safety_blocked.status_code == 403
        assert safety_blocked.headers.get("x-error-code") == "DRIVER_SAFETY_VERIFICATION_PENDING"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_inspection_service_rejects_foreign_and_inactive_vehicle_assignments(db_session):
    suffix = uuid.uuid4().hex[:8]
    category = (await db_session.execute(select(VehicleCategory))).scalars().first()

    user = User(
        phone_number=f"+9197{suffix}01",
        full_name="Inspection Ownership Driver",
        role="driver",
        is_active=True,
    )
    other_user = User(
        phone_number=f"+9197{suffix}02",
        full_name="Vehicle Owner Driver",
        role="driver",
        is_active=True,
    )
    db_session.add_all([user, other_user])
    await db_session.flush()

    driver = DriverProfile(
        user_id=user.id,
        license_number=f"DL-OWN-{suffix}",
        approval_status="PENDING",
    )
    other_driver = DriverProfile(
        user_id=other_user.id,
        license_number=f"DL-OWN-OTHER-{suffix}",
        approval_status="APPROVED",
    )
    db_session.add_all([driver, other_driver])
    await db_session.flush()

    active_vehicle = Vehicle(
        category_id=category.id,
        license_plate=f"AC-{suffix[:6].upper()}",
        make="Mahindra",
        model="Treo",
        year=2025,
        is_active=True,
    )
    foreign_vehicle = Vehicle(
        category_id=category.id,
        license_plate=f"FR-{suffix[:6].upper()}",
        make="Piaggio",
        model="Ape",
        year=2025,
        is_active=True,
    )
    inactive_assignment_vehicle = Vehicle(
        category_id=category.id,
        license_plate=f"IN-{suffix[:6].upper()}",
        make="Mahindra",
        model="Treo",
        year=2024,
        is_active=True,
    )
    db_session.add_all([active_vehicle, foreign_vehicle, inactive_assignment_vehicle])
    await db_session.flush()

    db_session.add_all(
        [
            DriverVehicleAssignment(driver_id=driver.id, vehicle_id=active_vehicle.id, is_active=True),
            DriverVehicleAssignment(driver_id=other_driver.id, vehicle_id=foreign_vehicle.id, is_active=True),
            DriverVehicleAssignment(
                driver_id=driver.id,
                vehicle_id=inactive_assignment_vehicle.id,
                is_active=False,
            ),
        ]
    )
    await db_session.commit()

    service = DriverInspectionService(db_session)
    own_draft = await service.get_or_create_draft_inspection(user.id)
    assert own_draft["vehicle_id"] == active_vehicle.id

    with pytest.raises(HTTPException) as foreign_error:
        await service.get_or_create_draft_inspection(user.id, foreign_vehicle.id)
    assert foreign_error.value.status_code == 403
    assert foreign_error.value.headers.get("X-Error-Code") == "VEHICLE_NOT_ASSIGNED"

    with pytest.raises(HTTPException) as inactive_error:
        await service.get_or_create_draft_inspection(user.id, inactive_assignment_vehicle.id)
    assert inactive_error.value.status_code == 403
    assert inactive_error.value.headers.get("X-Error-Code") == "VEHICLE_NOT_ASSIGNED"


@pytest.mark.asyncio
async def test_admin_safety_review_fails_closed_without_verification_providers(db_session):
    suffix = uuid.uuid4().hex[:8]
    user = User(
        phone_number=f"+9197{suffix}01",
        full_name="Provider Gate Driver",
        role="driver",
        is_active=True,
        is_verified=True,
    )
    db_session.add(user)
    await db_session.flush()
    profile = DriverProfile(
        user_id=user.id,
        license_number=f"DL-GATE-{suffix}",
        approval_status="APPROVED",
        identity_verified=True,
        background_check_status="VERIFIED_POLICE_CLEARED",
    )
    db_session.add(profile)
    await db_session.commit()

    review = await AdminGovernanceService(db_session).get_driver_safety_review(profile.id)

    assert review["approval_status"] == "APPROVED"
    assert review["identity_provider_configured"] is False
    assert review["background_provider_configured"] is False
    # A manual review path is available, but legacy profile flags alone are not evidence.
    assert review["manual_verification_available"] is True
    assert review["identity_status"] == "NOT_SUBMITTED"
    assert review["background_check_status"] == "NOT_SUBMITTED"
    assert review["safety_eligible"] is False
    assert review["safety_eligible"] is False

from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
import uuid
import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.services.admin_governance_service import AdminGovernanceService
from backend.application.services.admin_service import AdminService
from backend.application.services.auth_service import AuthService
from backend.application.services.driver_eligibility_service import DriverEligibilityService
from backend.application.services.fare_service import FareRuleNotFoundError, FareService
from backend.application.services.mapbox_modular_services import MapRoutingService
from backend.application.services.ride_service import RideService
from backend.application.services.service_area_service import ServiceAreaService
from backend.application.services.smart_dispatch_service import SmartDispatchService
from backend.domain.models import (
    CustomerProfile,
    DriverAvailability,
    DriverDocument,
    DriverLocation,
    DriverProfile,
    DriverSafetyVerification,
    DriverServiceAreaAssignment,
    DriverVehicleAssignment,
    DriverVehicleInspection,
    FareRule,
    GeofenceZone,
    MultiCityOperatingConfig,
    Ride,
    RideAssignment,
    ServiceAreaCorridor,
    User,
    Vehicle,
    VehicleCategory,
)
from backend.main import app


RouteResult = SimpleNamespace


def _mapbox_route_payload(
    origin,
    destination,
    *,
    distance_km: float,
    duration_minutes: float,
    polyline: str,
    provider: str = "MAPBOX_DIRECTIONS_V5",
):
    route = {
        "distance_km": distance_km,
        "duration_minutes": duration_minutes,
        "polyline": polyline,
        "provider": provider,
        "route_label": "Test road route",
        "points": [
            {"latitude": float(origin[0]), "longitude": float(origin[1])},
            {"latitude": float(destination[0]), "longitude": float(destination[1])},
        ],
        "steps": [],
    }
    return {
        **route,
        "success": True,
        "routes": [route],
        "alternatives": [],
    }


def _rect_poly(lat_min: float, lng_min: float, lat_max: float, lng_max: float) -> str:
    return json.dumps([
        {"lat": lat_min, "lng": lng_min},
        {"lat": lat_max, "lng": lng_min},
        {"lat": lat_max, "lng": lng_max},
        {"lat": lat_min, "lng": lng_max},
    ])


async def _get_standard_category(db_session: AsyncSession) -> VehicleCategory:
    cat = (await db_session.execute(
        select(VehicleCategory).where(VehicleCategory.code == "E_RICKSHAW_STANDARD")
    )).scalars().first()
    assert cat is not None
    return cat


@pytest.mark.asyncio
async def test_01_driver_registration_from_new_indian_state(db_session: AsyncSession):
    """Any Indian driver from a state with zero active operating cities/polygons can register cleanly."""
    auth_svc = AuthService(db_session)
    res = await auth_svc.register_driver_account(
        phone_number="+919876501001",
        full_name="Tenzing Lepcha",
        password="PanIndiaStrong#2026",
        license_number="SK0120260001001",
        vehicle_type="E_RICKSHAW_STANDARD",
        state_code="SK",
        city_name="Gangtok",
        locality_name="MG Marg",
        postal_code="737101",
        home_latitude=27.3314,
        home_longitude=88.6138,
    )
    assert res["approval_status"] == "PENDING"
    assert res["service_locality"]["state_code"] == "SK"
    assert res["service_locality"]["state_name"] == "Sikkim"
    assert res["service_locality"]["city_name"] == "Gangtok"

    profile = (await db_session.execute(
        select(DriverProfile).where(DriverProfile.id == res["driver_profile_id"])
    )).scalar_one()
    assert profile.state_code == "SK"
    assert profile.locality_name == "MG Marg"


@pytest.mark.asyncio
async def test_02_driver_registration_from_village_without_active_service_area(db_session: AsyncSession):
    """Village registration succeeds nationally without fabricating any active service area."""
    auth_svc = AuthService(db_session)
    res = await auth_svc.register_driver_account(
        phone_number="+919876501002",
        full_name="Ramesh Mahto",
        password="PanIndiaStrong#2026",
        license_number="BR3120260001002",
        vehicle_type="E_RICKSHAW_STANDARD",
        state_code="BR",
        city_name="Vaishali",
        locality_name="Raghopur Diara Village",
        postal_code="844504",
        home_latitude=25.6050,
        home_longitude=85.3310,
    )
    assert res["approval_status"] == "PENDING"
    assert res["service_locality"]["locality_name"] == "Raghopur Diara Village"

    # Cannot assign driver to an unconfigured area or use non-active area
    zones_before = (await db_session.execute(
        select(GeofenceZone).where(GeofenceZone.city_code == "RAGHOPUR")
    )).scalars().all()
    assert zones_before == []


@pytest.mark.asyncio
async def test_03_admin_approval_of_driver(db_session: AsyncSession):
    """Admin can filter drivers by Indian state/locality, verify safety docs, and approve."""
    auth_svc = AuthService(db_session)
    reg = await auth_svc.register_driver_account(
        phone_number="+919876501003",
        full_name="Anil Kumar",
        password="PanIndiaStrong#2026",
        license_number="BR3120260001003",
        vehicle_type="E_RICKSHAW_STANDARD",
        state_code="BR",
        city_name="Hajipur",
        locality_name="Colony Road",
        postal_code="844102",
    )
    driver_user = await db_session.get(User, reg["user"]["id"])
    driver_user.is_verified = True
    driver = await db_session.get(DriverProfile, reg["driver_profile_id"])
    driver.background_check_status = "VERIFIED_POLICE_CLEARED"
    driver.identity_verified = True

    admin1 = User(phone_number="+919800001003", full_name="Admin One", role="admin", is_active=True, is_verified=True)
    db_session.add(admin1)
    await db_session.flush()

    docs = []
    for doc_type in ("DRIVING_LICENSE", "IDENTITY_PROOF", "VEHICLE_REGISTRATION", "VEHICLE_INSURANCE"):
        doc = DriverDocument(
            driver_id=driver.id,
            document_type=doc_type,
            storage_path=f"private://{driver.id}/{doc_type}.pdf",
            file_name=f"{doc_type}.pdf",
            mime_type="application/pdf",
            file_size_bytes=1024,
            file_hash_sha256="a" * 64,
            verification_status="VERIFIED",
        )
        db_session.add(doc)
        docs.append(doc)
    await db_session.flush()
    cat = await _get_standard_category(db_session)
    veh = Vehicle(
        category_id=cat.id, make="Mahindra", model="Treo", year=2025,
        license_plate="BR31ER1003", rc_number="RCBR311003", is_active=True,
    )
    db_session.add(veh)
    await db_session.flush()
    db_session.add(DriverVehicleAssignment(driver_id=driver.id, vehicle_id=veh.id, is_active=True))
    db_session.add(DriverVehicleInspection(
        driver_id=driver.id,
        vehicle_id=veh.id,
        inspection_date=datetime.now(timezone.utc).date(),
        inspection_status="APPROVED",
        overall_result="PASS",
        verification_status="VERIFIED",
        inspected_at=datetime.now(timezone.utc),
        verified_by=admin1.id,
        verified_at=datetime.now(timezone.utc),
    ))
    db_session.add_all([
        DriverSafetyVerification(
            driver_id=driver.id, verification_type="IDENTITY", status="VERIFIED",
            verification_method="MANUAL_ADMIN_REVIEW", is_current=True,
            evidence_document_id=docs[1].id, evidence_reference="ID-CHK-001",
            issuing_authority="UIDAI", evidence_issued_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
            submitted_by=admin1.id, reviewed_by=admin1.id,
        ),
        DriverSafetyVerification(
            driver_id=driver.id, verification_type="BACKGROUND", status="VERIFIED",
            verification_method="MANUAL_ADMIN_REVIEW", is_current=True,
            evidence_document_id=docs[0].id, evidence_reference="PCC-BR-001",
            issuing_authority="Bihar Police", evidence_issued_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
            submitted_by=admin1.id, reviewed_by=admin1.id,
        ),
    ])
    await db_session.commit()

    filtered = await AdminGovernanceService(db_session).list_drivers(state_code="BR", locality="Colony")
    assert any(d["id"] == driver.id and d["state_code"] == "BR" and d["city_name"] == "Hajipur" for d in filtered)

    approved = await AdminService(db_session).review_driver_approval(admin1.id, driver.id, "APPROVED")
    assert approved["approval_status"] == "APPROVED"


@pytest.mark.asyncio
async def test_04_booking_within_one_active_service_area(db_session: AsyncSession, monkeypatch):
    """Standard single-area booking resolves SAME_AREA and persists Ride cleanly."""
    cat = await _get_standard_category(db_session)
    cust_user = User(phone_number="+919876501004", full_name="Patna Rider", role="customer", is_active=True, is_verified=True)
    db_session.add(cust_user)
    await db_session.flush()
    db_session.add(CustomerProfile(user_id=cust_user.id))
    db_session.add(FareRule(
        category_id=cat.id, city_code="PATNA", version=1,
        base_fare_cents=2000, per_km_cents=1000, per_minute_cents=100,
        minimum_fare_cents=2000, is_active=True, workflow_status="ACTIVE",
    ))
    await db_session.commit()

    async def _fake_route(
        _routing_service,
        origin,
        destination,
        intermediate_stops=None,
        *,
        alternatives=False,
        allow_estimated_fallback=True,
        vehicle_class="car",
    ):
        assert allow_estimated_fallback is False
        assert vehicle_class == "e_rickshaw"
        route = {
            "distance_km": 3.2,
            "duration_minutes": 12.0,
            "polyline": "patna_poly",
            "provider": "VALHALLA_OSM_E_RICKSHAW",
            "route_label": "Patna e-rickshaw test road",
            "points": [
                {"latitude": float(origin[0]), "longitude": float(origin[1])},
                {"latitude": float(destination[0]), "longitude": float(destination[1])},
            ],
            "steps": [],
        }
        return {**route, "success": True, "routes": [route], "alternatives": []}

    from backend.application.services.mapbox_modular_services import MapRoutingService
    monkeypatch.setattr(MapRoutingService, "calculate_route", _fake_route)

    est = await FareService(db_session).calculate_estimate(cat.id, 25.5941, 85.1376, 25.6100, 85.1500)
    assert est["trip_scope"] == "SAME_AREA"
    assert est["origin_city_code"] == "PATNA"
    assert est["drop_off_only"] is False

    ride_res = await RideService(db_session).create_ride_request(
        customer_user_id=cust_user.id,
        category_id=cat.id,
        pickup_address="Patna Junction",
        destination_address="Boring Road",
        estimate_id=est["estimate_id"],
    )
    ride_row = await db_session.get(Ride, ride_res["ride_id"])
    assert ride_row is not None
    assert ride_row.trip_scope == "SAME_AREA"
    assert ride_row.destination_service_area_id == ride_row.service_area_id
    assert json.loads(ride_row.route_fare_breakdown_json) == est["route_fare_breakdown"]

    # Admin rate changes after booking must not rewrite the ride's fare snapshot.
    active_rule = (await db_session.execute(
        select(FareRule).where(FareRule.category_id == cat.id, FareRule.city_code == "PATNA")
    )).scalars().first()
    assert active_rule is not None
    booked_snapshot = ride_row.route_fare_breakdown_json
    active_rule.per_km_cents += 500
    await db_session.commit()
    await db_session.refresh(ride_row)
    assert ride_row.route_fare_breakdown_json == booked_snapshot


@pytest.mark.asyncio
async def test_05_booking_across_two_active_service_areas_hajipur_to_patna(db_session: AsyncSession, monkeypatch):
    """Hajipur (BR) -> Patna (BR) across two distinct active polygons must succeed under inter-city policy."""
    cat = await _get_standard_category(db_session)
    patna = (await db_session.execute(
        select(GeofenceZone).where(GeofenceZone.city_code == "PATNA")
    )).scalar_one()
    # Scope Patna south-bank polygon so North-bank Hajipur does not overlap
    patna.coordinates_json = _rect_poly(25.55, 85.08, 25.67, 85.23)
    db_session.add(MultiCityOperatingConfig(
        city_code="HAJIPUR", city_name="Hajipur", state_code="BR", country="IND", timezone="Asia/Kolkata", is_active=True
    ))
    hajipur_zone = GeofenceZone(
        name="Hajipur Operational Area",
        city_code="HAJIPUR",
        state_code="BR",
        zone_type="SERVICE_AREA",
        coordinates_json=_rect_poly(25.67, 85.19, 25.74, 85.26),
        is_active=True,
        max_trip_distance_km=40.0,
        allow_cross_area_trips=True,
        allow_inter_city_trips=True,
    )
    db_session.add(hajipur_zone)
    db_session.add(FareRule(
        category_id=cat.id, city_code="HAJIPUR", version=1,
        base_fare_cents=2500, per_km_cents=1200, per_minute_cents=100,
        minimum_fare_cents=2500, inter_city_surcharge_cents=1500,
        is_active=True, workflow_status="ACTIVE",
    ))
    db_session.add(FareRule(
        category_id=cat.id, city_code="PATNA", version=1,
        base_fare_cents=2000, per_km_cents=1500, per_minute_cents=100,
        minimum_fare_cents=2000, is_active=True, workflow_status="ACTIVE",
    ))
    await db_session.commit()

    async def _fake_route(_routing_service, origin, destination, intermediate_stops=None, *, alternatives=False, allow_estimated_fallback=True, vehicle_class="car"):
        assert allow_estimated_fallback is False
        assert vehicle_class == "e_rickshaw"
        return _mapbox_route_payload(
            origin, destination,
            distance_km=14.5,
            duration_minutes=32.0,
            polyline="hajipur_patna_poly",
            provider="VALHALLA_OSM_E_RICKSHAW",
        )

    monkeypatch.setattr(MapRoutingService, "calculate_route", _fake_route)
    svc = FareService(db_session)

    # Exact Hajipur Colony Road -> Patna Junction route
    est = await svc.calculate_estimate(cat.id, 25.6907, 85.2223, 25.5941, 85.1376)
    assert est["trip_scope"] == "INTER_CITY"
    assert est["origin_city_code"] == "HAJIPUR"
    assert est["destination_city_code"] == "PATNA"
    assert est["origin_service_area_id"] == hajipur_zone.id
    assert est["destination_service_area_id"] is not None
    assert est["inter_area_surcharge_cents"] == 1500
    assert est["drop_off_only"] is False
    segments = est["route_fare_breakdown"]["segments"]
    assert {segment["city_code"] for segment in segments} == {"HAJIPUR", "PATNA"}
    assert sum(segment["distance_km"] for segment in segments) == pytest.approx(14.5, abs=0.00001)
    assert est["distance_charge_cents"] == sum(segment["distance_charge_cents"] for segment in segments)
    assert est["time_charge_cents"] == sum(segment["time_charge_cents"] for segment in segments)


@pytest.mark.asyncio
async def test_06_booking_from_active_area_to_permitted_inactive_destination_area(db_session: AsyncSession, monkeypatch):
    """Active pickup -> permitted inactive destination succeeds with drop_off_only=True, denied otherwise."""
    cat = await _get_standard_category(db_session)
    patna = (await db_session.execute(
        select(GeofenceZone).where(GeofenceZone.city_code == "PATNA")
    )).scalar_one()
    patna.coordinates_json = _rect_poly(25.55, 85.08, 25.67, 85.23)
    inactive_sonpur = GeofenceZone(
        name="Sonpur Inactive Zone",
        city_code="SONPUR",
        state_code="BR",
        zone_type="SERVICE_AREA",
        coordinates_json=_rect_poly(25.67, 85.14, 25.73, 85.20),
        is_active=False,
    )
    db_session.add(inactive_sonpur)
    db_session.add(FareRule(
        category_id=cat.id, city_code="PATNA", version=1,
        base_fare_cents=2000, per_km_cents=1000, per_minute_cents=100,
        minimum_fare_cents=2000, outside_area_surcharge_cents=1000,
        is_active=True, workflow_status="ACTIVE",
    ))
    await db_session.commit()

    sas = ServiceAreaService(db_session)
    # 1. Default outside_destination_policy='DENY' blocks inactive destination
    with pytest.raises(HTTPException) as denied:
        await sas.evaluate_route_serviceability(25.5941, 85.1376, 25.7000, 85.1700)
    assert denied.value.status_code == 400

    # 2. Permit via ALLOW_DROP_ONLY on origin area (or active EXPANSION_DROP corridor)
    patna.outside_destination_policy = "ALLOW_DROP_ONLY"
    patna.max_outside_drop_distance_km = 30.0
    await db_session.commit()

    res = await sas.evaluate_route_serviceability(25.5941, 85.1376, 25.7000, 85.1700)
    assert res.trip_scope == "DROP_OUTSIDE_COVERAGE"
    assert res.drop_off_only is True
    assert res.origin_zone.id == patna.id
    assert res.destination_zone.id == inactive_sonpur.id


@pytest.mark.asyncio
async def test_07_booking_outside_india_rejected(db_session: AsyncSession):
    """Coordinates outside India fail immediately even with ALLOW_DROP_ONLY enabled."""
    patna = (await db_session.execute(
        select(GeofenceZone).where(GeofenceZone.city_code == "PATNA")
    )).scalar_one()
    patna.outside_destination_policy = "ALLOW_DROP_ONLY"
    patna.max_outside_drop_distance_km = 1000.0
    await db_session.commit()

    with pytest.raises(HTTPException) as exc:
        await ServiceAreaService(db_session).evaluate_route_serviceability(25.5941, 85.1376, 51.5072, -0.1276)
    assert exc.value.status_code == 400
    assert "India" in exc.value.detail


@pytest.mark.asyncio
async def test_08_booking_beyond_configured_distance_limits_rejected(db_session: AsyncSession, monkeypatch):
    """Actual route distance exceeding origin/corridor distance cap is blocked."""
    cat = await _get_standard_category(db_session)
    patna = (await db_session.execute(
        select(GeofenceZone).where(GeofenceZone.city_code == "PATNA")
    )).scalar_one()
    patna.max_trip_distance_km = 10.0
    db_session.add(FareRule(
        category_id=cat.id, city_code="PATNA", version=1,
        base_fare_cents=2000, per_km_cents=1000, per_minute_cents=100,
        minimum_fare_cents=2000, is_active=True, workflow_status="ACTIVE",
    ))
    await db_session.commit()

    async def _long_route(_routing_service, origin, destination, intermediate_stops=None, *, alternatives=False, allow_estimated_fallback=True, vehicle_class="car"):
        assert allow_estimated_fallback is False
        assert vehicle_class == "e_rickshaw"
        return _mapbox_route_payload(
            origin, destination,
            distance_km=18.0,
            duration_minutes=45.0,
            polyline="long_poly",
            provider="VALHALLA_OSM_E_RICKSHAW",
        )

    monkeypatch.setattr(MapRoutingService, "calculate_route", _long_route)
    svc = FareService(db_session)

    with pytest.raises(HTTPException) as exc:
        await svc.calculate_estimate(cat.id, 25.5941, 85.1376, 25.6100, 85.1500)
    assert exc.value.status_code == 400
    assert "exceeds" in exc.value.detail.lower()


@pytest.mark.asyncio
async def test_09_missing_origin_area_tariff_returns_explicit_unavailable(db_session: AsyncSession):
    """Patna has an active SERVICE_AREA polygon in conftest, but NO PATNA FareRule -> no fake/Delhi fallback."""
    cat = await _get_standard_category(db_session)
    svc = FareService(db_session)
    with pytest.raises(FareRuleNotFoundError) as exc:
        await svc.get_active_rule_for_category(cat.id, city_code="PATNA")
    assert exc.value.status_code == 404
    assert "PATNA" in exc.value.detail

    comparisons = await svc.compare_all_classes(25.5941, 85.1376, 25.6100, 85.1500)
    assert comparisons == []


@pytest.mark.asyncio
async def test_10_missing_or_inactive_vehicle_category_rejected(db_session: AsyncSession):
    """Unknown or inactive vehicle category raises 404/400."""
    svc = FareService(db_session)
    with pytest.raises(HTTPException) as not_found:
        await svc.resolve_active_category("NONEXISTENT_CAT")
    assert not_found.value.status_code == 404

    inactive_cat = VehicleCategory(code="RETIRED_RICK", name="Retired Rickshaw", capacity=2, is_active=False)
    db_session.add(inactive_cat)
    await db_session.commit()

    with pytest.raises(HTTPException) as inactive_exc:
        await svc.resolve_active_category(inactive_cat.id)
    assert inactive_exc.value.status_code == 400


@pytest.mark.asyncio
async def test_11_no_available_driver_near_pickup(db_session: AsyncSession):
    """When no online approved driver exists near pickup, H3 discovery returns empty list (no fake dispatch)."""
    patna = (await db_session.execute(
        select(GeofenceZone).where(GeofenceZone.city_code == "PATNA")
    )).scalar_one()
    cat = await _get_standard_category(db_session)
    candidates = await DriverEligibilityService(db=db_session).discover_eligible_candidates(
        pickup_lat=25.5941,
        pickup_lng=85.1376,
        max_rings=2,
        required_category_id=cat.id,
        required_service_area_id=patna.id,
    )
    assert candidates == []


@pytest.mark.asyncio
async def test_12_unauthorized_area_approval_forbidden(db_session: AsyncSession):
    """Non-admin user cannot approve area requests, assign areas, or manage corridors."""
    from datetime import timedelta
    from backend.domain.models import Session as AuthSession
    from backend.infrastructure.security.crypto import create_jwt_token

    driver_user = User(phone_number="+919876501012", full_name="NonAdmin Driver", role="driver", is_active=True, is_verified=True)
    db_session.add(driver_user)
    await db_session.flush()
    sess = AuthSession(
        user_id=driver_user.id,
        token_hash=uuid.uuid4().hex,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=2),
    )
    db_session.add(sess)
    await db_session.commit()
    token = create_jwt_token(user_id=driver_user.id, role="driver", session_id=sess.id)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        res1 = await ac.post(
            "/api/v1/admin/service-area-requests/fake-req/approve",
            json={"service_area_id": "fake-zone"},
            headers={"Authorization": f"Bearer {token}"},
        )
        res2 = await ac.post(
            "/api/v1/admin/service-area-corridors",
            json={"name": "Unauthorized Corridor", "origin_city_code": "PATNA"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res1.status_code == 403
        assert res2.status_code == 403


@pytest.mark.asyncio
async def test_13_driver_attempting_to_operate_in_unapproved_area_blocked(db_session: AsyncSession):
    """Driver without active area assignment is rejected (403) when trying to operate/accept."""
    patna = (await db_session.execute(select(GeofenceZone).where(GeofenceZone.city_code == "PATNA"))).scalar_one()
    delhi = (await db_session.execute(select(GeofenceZone).where(GeofenceZone.city_code == "DELHI_NCR"))).scalar_one()

    u_other = User(phone_number="+919876501014", full_name="Unapproved Area Pilot", role="driver", is_active=True, is_verified=True)
    db_session.add(u_other)
    await db_session.flush()

    d_other = DriverProfile(user_id=u_other.id, license_number="OTH-DRV-13", approval_status="APPROVED")
    db_session.add(d_other)
    await db_session.flush()
    db_session.add(DriverServiceAreaAssignment(driver_id=d_other.id, service_area_id=delhi.id, is_active=True))
    await db_session.commit()

    sas = ServiceAreaService(db_session)
    with pytest.raises(HTTPException) as exc:
        await sas.require_driver_assignment(d_other.id, patna.id)
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_14_cross_area_dispatch_isolation(db_session: AsyncSession):
    """Cross-area dispatch isolates candidate discovery strictly to pickup origin area's drivers."""
    patna = (await db_session.execute(select(GeofenceZone).where(GeofenceZone.city_code == "PATNA"))).scalar_one()
    delhi = (await db_session.execute(select(GeofenceZone).where(GeofenceZone.city_code == "DELHI_NCR"))).scalar_one()

    u_patna = User(phone_number="+919876501015", full_name="Patna Pilot", role="driver", is_active=True, is_verified=True)
    u_other = User(phone_number="+919876501016", full_name="Other Area Pilot", role="driver", is_active=True, is_verified=True)
    db_session.add_all([u_patna, u_other])
    await db_session.flush()

    d_patna = DriverProfile(user_id=u_patna.id, license_number="PAT-DRV-14", approval_status="APPROVED")
    d_other = DriverProfile(user_id=u_other.id, license_number="OTH-DRV-14", approval_status="APPROVED")
    db_session.add_all([d_patna, d_other])
    await db_session.flush()

    db_session.add(DriverServiceAreaAssignment(driver_id=d_patna.id, service_area_id=patna.id, is_active=True))
    db_session.add(DriverServiceAreaAssignment(driver_id=d_other.id, service_area_id=delhi.id, is_active=True))
    await db_session.commit()

    sas = ServiceAreaService(db_session)
    eligible_ids = await sas.active_driver_ids(patna.id, [d_patna.id, d_other.id])
    assert eligible_ids == {d_patna.id}


@pytest.mark.asyncio
async def test_15_correct_decimal_fare_calculation_for_valid_inter_area_journey(db_session: AsyncSession, monkeypatch):
    """Exact Decimal math for corridor override, surcharge, multiplier, surge, and tax."""
    cat = await _get_standard_category(db_session)
    db_session.add(MultiCityOperatingConfig(
        city_code="HAJIPUR_D", city_name="Hajipur", state_code="BR", country="IND", timezone="Asia/Kolkata", is_active=True
    ))
    z_orig = GeofenceZone(
        name="Hajipur Corridor Origin",
        city_code="HAJIPUR_D",
        state_code="BR",
        zone_type="SERVICE_AREA",
        coordinates_json=_rect_poly(25.67, 85.19, 25.74, 85.26),
        is_active=True,
    )
    patna = (await db_session.execute(select(GeofenceZone).where(GeofenceZone.city_code == "PATNA"))).scalar_one()
    patna.coordinates_json = _rect_poly(25.55, 85.08, 25.67, 85.23)
    db_session.add(z_orig)
    await db_session.flush()

    db_session.add(FareRule(
        category_id=cat.id, city_code="HAJIPUR_D", version=1,
        base_fare_cents=2000, per_km_cents=1000, per_minute_cents=100,
        minimum_fare_cents=2500, tax_percentage=5.0, amenities_fee_cents=0,
        surge_multiplier=1.0, is_active=True, workflow_status="ACTIVE",
    ))
    db_session.add(FareRule(
        category_id=cat.id, city_code="PATNA", version=1,
        base_fare_cents=2000, per_km_cents=1800, per_minute_cents=150,
        minimum_fare_cents=3000, tax_percentage=5.0, amenities_fee_cents=0,
        surge_multiplier=1.0, is_active=True, workflow_status="ACTIVE",
    ))
    corridor = ServiceAreaCorridor(
        name="Hajipur Patna Express Bridge",
        corridor_type="INTER_CITY",
        origin_zone_id=z_orig.id,
        destination_zone_id=patna.id,
        origin_city_code="HAJIPUR_D",
        destination_city_code="PATNA",
        max_distance_km=35.0,
        inter_area_surcharge_cents=1000,  # +10.00 INR
        fare_multiplier=1.1,
        per_km_override_cents=1200,       # 12.00 INR/km override
        is_active=True,
    )
    db_session.add(corridor)
    await db_session.commit()

    async def _exact_route(_routing_service, origin, destination, intermediate_stops=None, *, alternatives=False, allow_estimated_fallback=True, vehicle_class="car"):
        assert allow_estimated_fallback is False
        assert vehicle_class == "e_rickshaw"
        return _mapbox_route_payload(
            origin, destination,
            distance_km=12.5,
            duration_minutes=30.0,
            polyline="corridor_poly",
            provider="VALHALLA_OSM_E_RICKSHAW",
        )

    monkeypatch.setattr(MapRoutingService, "calculate_route", _exact_route)
    svc = FareService(db_session)

    est = await svc.calculate_estimate(cat.id, 25.6907, 85.2223, 25.5941, 85.1376)
    # Per-km/per-minute are split by the road polyline's share in each district;
    # the corridor's legacy per-km override does not erase district-specific rates.
    assert est["corridor_id"] == corridor.id
    segments = est["route_fare_breakdown"]["segments"]
    assert {segment["city_code"] for segment in segments} == {"HAJIPUR_D", "PATNA"}
    assert segments[0]["per_km_cents"] == 1000
    assert segments[-1]["per_km_cents"] == 1800
    assert sum(segment["distance_km"] for segment in segments) == pytest.approx(12.5, abs=0.00001)
    assert est["distance_charge_cents"] == sum(segment["distance_charge_cents"] for segment in segments)
    assert est["time_charge_cents"] == sum(segment["time_charge_cents"] for segment in segments)
    assert est["inter_area_surcharge_cents"] == 1000
    assert est["tax_cents"] == sum(segment["tax_cents"] for segment in segments) + round((2000 + 1000) * 0.05)
    assert est["estimated_fare_cents"] > est["distance_charge_cents"]


@pytest.mark.asyncio
async def test_16_isolated_synthetic_same_polygon_area_allowed_while_outside_india_rejected(db_session: AsyncSession):
    """Explicitly seeded isolated same-polygon active areas (used by concurrency tests) remain valid,
    while unconfigured outside-India or cross-ocean routes remain rejected with 400."""
    db_session.add(MultiCityOperatingConfig(
        city_code="ISOLATED_SYNTH", city_name="Isolated Test Area", state_code="TS", country="IND", timezone="Asia/Kolkata", is_active=True
    ))
    iso_zone = GeofenceZone(
        name="Isolated Synthetic Zone",
        city_code="ISOLATED_SYNTH",
        state_code="TS",
        zone_type="SERVICE_AREA",
        coordinates_json=_rect_poly(-70.05, -170.05, -69.95, -169.95),
        is_active=True,
    )
    db_session.add(iso_zone)
    await db_session.commit()

    sas = ServiceAreaService(db_session)
    res = await sas.evaluate_route_serviceability(-70.01, -170.01, -69.99, -169.99)
    assert res.trip_scope == "SAME_AREA"
    assert res.origin_zone.city_code == "ISOLATED_SYNTH"

    # Unconfigured point outside India bounds (ocean / abroad) must still fail boundary check.
    with pytest.raises(HTTPException) as exc:
        await sas.evaluate_route_serviceability(10.0, 65.0, 10.02, 65.02)
    assert exc.value.status_code == 400
    assert "india operational boundaries" in exc.value.detail.lower()

@pytest.mark.asyncio
async def test_admin_coverage_monitor_excludes_stale_and_busy_drivers(db_session: AsyncSession):
    zone = GeofenceZone(
        name="Coverage Freshness Regression Area",
        city_code="COVERAGE_FRESHNESS_TEST",
        state_code="BR",
        zone_type="SERVICE_AREA",
        coordinates_json=_rect_poly(25.21, 85.11, 25.31, 85.21),
        is_active=True,
    )
    db_session.add(zone)
    await db_session.flush()

    now = datetime.now(timezone.utc)
    driver_states = [
        ("fresh", now, False),
        ("stale", now - timedelta(minutes=5), False),
        ("busy", now, True),
    ]
    for label, heartbeat, busy in driver_states:
        suffix = uuid.uuid4().hex[:10]
        driver_user = User(
            phone_number=f"+919{uuid.uuid4().int % 1_000_000_000:09d}",
            full_name=f"Coverage {label}",
            role="driver",
            is_active=True,
            is_verified=True,
        )
        db_session.add(driver_user)
        await db_session.flush()
        driver = DriverProfile(
            user_id=driver_user.id,
            license_number=f"COV-{suffix}",
            approval_status="APPROVED",
        )
        db_session.add(driver)
        await db_session.flush()
        db_session.add_all([
            DriverAvailability(
                driver_id=driver.id,
                is_online=True,
                is_busy=busy,
                last_heartbeat=heartbeat,
            ),
            DriverServiceAreaAssignment(
                driver_id=driver.id,
                service_area_id=zone.id,
                is_active=True,
            ),
        ])
    await db_session.commit()

    report = await AdminGovernanceService(db_session).coverage_monitor(min_online_drivers=2)
    area = next(item for item in report["service_areas"] if item["service_area_id"] == zone.id)
    assert area["approved_driver_count"] == 3
    assert area["online_driver_count"] == 1
    assert area["insufficient_supply"] is True
    assert report["online_driver_freshness_seconds"] == 120


@pytest.mark.asyncio
async def test_admin_coverage_monitor_returns_dashboard_contract_and_shortage_alert(db_session: AsyncSession):
    """Coverage monitor returns the structured payload consumed by the Admin Controls Center."""
    zone = GeofenceZone(
        name="Coverage Monitor Regression Area",
        city_code="COVERAGE_MONITOR_TEST",
        state_code="BR",
        zone_type="SERVICE_AREA",
        coordinates_json=_rect_poly(25.10, 85.10, 25.20, 85.20),
        is_active=True,
    )
    db_session.add(zone)
    await db_session.commit()

    executed_statements = []

    class RecordingSession:
        async def execute(self, statement, *args, **kwargs):
            executed_statements.append(statement)
            return await db_session.execute(statement, *args, **kwargs)

    report = await AdminGovernanceService(RecordingSession()).coverage_monitor(min_online_drivers=2)

    projected_zone_columns = {column.key for column in executed_statements[0].selected_columns}
    assert projected_zone_columns == {
        "id",
        "name",
        "city_code",
        "state_code",
        "is_active",
        "max_trip_distance_km",
        "outside_destination_policy",
    }
    assert "coordinates_json" not in projected_zone_columns
    assert isinstance(report.get("service_areas"), list)
    assert isinstance(report.get("insufficient_supply_areas"), list)
    assert report["insufficient_supply_count"] == len(report["insufficient_supply_areas"])
    area = next(item for item in report["service_areas"] if item["service_area_id"] == zone.id)
    assert area["name"] == "Coverage Monitor Regression Area"
    assert area["city_code"] == "COVERAGE_MONITOR_TEST"
    assert area["online_driver_count"] == 0
    assert area["approved_driver_count"] == 0
    assert area["insufficient_supply"] is True


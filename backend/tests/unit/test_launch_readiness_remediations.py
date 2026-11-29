"""Targeted regression tests verifying Launch Readiness remediation fixes."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from backend.application.services.driver_service import DriverService
from backend.application.services.gift_card_service import GiftCardService
from backend.application.services.loyalty_feedback_service import LoyaltyFeedbackService
from backend.application.services.promo_pass_service import PromoPassService
from backend.application.services.settlement_advanced_service import SettlementAdvancedService
from backend.application.services.support_advanced_service import SupportAdvancedService
from backend.domain.models import (
    CustomerProfile,
    DriverProfile,
    DriverWallet,
    FareRule,
    GiftCard,
    Ride,
    RidePass,
    User,
    VehicleCategory,
)
from backend.main import app


@pytest.mark.asyncio
async def test_free_money_exploits_blocked(db_session):
    """Verify ride pass, zero-balance tip, uncompleted refund, gift card PIN bypass, corporate & split guards."""
    uid = uuid.uuid4().hex[:8]
    cust_user = User(phone_number=f"+919500{uid[:6]}", email=f"cust_{uid}@test.in", role="customer", is_active=True)
    drv_user = User(phone_number=f"+919501{uid[:6]}", email=f"drv_{uid}@test.in", role="driver", is_active=True)
    db_session.add_all([cust_user, drv_user])
    await db_session.flush()

    cust = CustomerProfile(user_id=cust_user.id)
    drv = DriverProfile(user_id=drv_user.id, approval_status="APPROVED", license_number=f"DL-{uid}")
    db_session.add_all([cust, drv])
    await db_session.flush()

    cat = VehicleCategory(id=f"cat_{uid}", code=f"CAT_{uid}", name="Eco", description="EV", capacity=4)
    rule = FareRule(id=f"rule_{uid}", category_id=cat.id, base_fare_cents=2000, per_km_cents=500, per_minute_cents=100, minimum_fare_cents=2000)
    ride_pass = RidePass(id=f"pass_{uid}", code=f"PASS_{uid}", name="Commuter", price_cents=19900, validity_days=30, total_rides=10, is_active=True)
    db_session.add_all([cat, rule, ride_pass])
    await db_session.flush()

    completed_ride = Ride(
        customer_id=cust.id,
        assigned_driver_id=drv.id,
        vehicle_category_id=cat.id,
        fare_rule_id=rule.id,
        status="COMPLETED",
        pickup_address="A",
        pickup_latitude=28.60,
        pickup_longitude=77.20,
        destination_address="B",
        destination_latitude=28.65,
        destination_longitude=77.25,
        start_otp="1234",
        estimated_distance_km=5.0,
        estimated_duration_minutes=15.0,
        estimated_fare_cents=5000,
        final_fare_cents=5000,
    )
    requested_ride = Ride(
        customer_id=cust.id,
        vehicle_category_id=cat.id,
        fare_rule_id=rule.id,
        status="REQUESTED",
        pickup_address="A",
        pickup_latitude=28.60,
        pickup_longitude=77.20,
        destination_address="B",
        destination_latitude=28.65,
        destination_longitude=77.25,
        start_otp="4321",
        estimated_distance_km=5.0,
        estimated_duration_minutes=15.0,
        estimated_fare_cents=5000,
    )
    card = GiftCard(
        code=f"GC-{uid.upper()}-TEST",
        pin="7890",
        initial_value_cents=10000,
        remaining_value_cents=10000,
        purchased_by_user_id=cust_user.id,
        expires_at=datetime.now(timezone.utc) + timedelta(days=30),
    )
    db_session.add_all([completed_ride, requested_ride, card])
    await db_session.commit()

    # 1. RidePass cannot be purchased with CASH or arbitrary non-WALLET string
    with pytest.raises(HTTPException) as exc_pass:
        await PromoPassService.purchase_ride_pass(db_session, cust_user.id, ride_pass.id, payment_method="CASH")
    assert exc_pass.value.status_code == 400

    # 2. Tipping without sufficient customer wallet balance fails closed without crediting driver
    with pytest.raises(HTTPException) as exc_tip:
        await LoyaltyFeedbackService(db_session).tip_driver(cust_user.id, completed_ride.id, 2000)
    assert exc_tip.value.status_code == 400
    d_wallet = await db_session.get(DriverWallet, drv.id)
    assert d_wallet is None

    # 3. Goodwill refund rejected on unpaid REQUESTED ride
    with pytest.raises(HTTPException) as exc_ref:
        await SupportAdvancedService(db_session).submit_refund_request(cust_user.id, requested_ride.id, "DELAYED_PICKUP", 2000, "Probe")
    assert exc_ref.value.status_code == 400

    # 4. GiftCard with PIN rejects missing or mismatched PIN
    gc_svc = GiftCardService(db_session)
    with pytest.raises(HTTPException) as exc_gc1:
        await gc_svc.check_gift_card_balance(card.code, pin=None)
    assert exc_gc1.value.status_code == 400
    with pytest.raises(HTTPException) as exc_gc2:
        await gc_svc.redeem_gift_card(cust_user.id, card.code, pin="0000")
    assert exc_gc2.value.status_code == 400

    # 5. Corporate settlement without approved CorporateAccount rejected 403
    settle_svc = SettlementAdvancedService(db_session)
    with pytest.raises(HTTPException) as exc_corp:
        await settle_svc.process_corporate_billing(completed_ride.id, cust_user.id)
    assert exc_corp.value.status_code == 403

    # 6. Split fare rejects custom shares exceeding total ride fare
    with pytest.raises(HTTPException) as exc_split:
        await settle_svc.initiate_split_fare(
            completed_ride.id,
            cust_user.id,
            [{"phone": "+919999999999", "name": "Guest", "amount_cents": 6000}],
        )
    assert exc_split.value.status_code == 400


@pytest.mark.asyncio
async def test_no_fake_vehicle_and_db_geofences(db_session):
    """Verify drivers without assigned vehicles get 404 and geofences list comes from DB."""
    from backend.domain.models import GeofenceZone
    import json

    uid = uuid.uuid4().hex[:8]
    drv_user = User(phone_number=f"+919502{uid[:6]}", email=f"drv2_{uid}@test.in", role="driver", is_active=True)
    zone = GeofenceZone(
        name=f"Test Zone {uid}",
        zone_type="SERVICE_AREA",
        city_code="DELHI_NCR",
        coordinates_json=json.dumps([{"lat": 28.60, "lng": 77.20}, {"lat": 28.62, "lng": 77.20}, {"lat": 28.61, "lng": 77.22}]),
        surge_multiplier=1.0,
        is_active=True,
    )
    db_session.add_all([drv_user, zone])
    await db_session.commit()

    with pytest.raises(HTTPException) as exc_veh:
        await DriverService(db_session).get_active_vehicle(drv_user.id)
    assert exc_veh.value.status_code == 404

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        res = await ac.get("/api/v1/location/geofences")
        assert res.status_code == 200
        body = res.json()
        zone_ids = {z["id"] for z in body["geofences"]}
        assert zone.id in zone_ids
        assert not (zone_ids & {"zone_cp_surge", "zone_ndls_transit", "zone_old_delhi_heritage"})

"""
PostgreSQL Concurrent Integration Tests for Financial Correctness & Row Locking.

Requires POSTGRES_TEST_DATABASE_URL pointing to a dedicated non-production PostgreSQL test database.
If POSTGRES_TEST_DATABASE_URL is not configured, tests skip cleanly without touching production DB.
"""
import asyncio
import hashlib
import hmac
import json
import os
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.application.services.payment_service import PaymentService
from backend.application.services.settlement_advanced_service import SettlementAdvancedService
from backend.application.services.wallet_service import WalletService
from backend.domain.models import (
    Base,
    CustomerProfile,
    FareEstimate,
    FareRule,
    GeofenceZone,
    Payment,
    PaymentOrderAttempt,
    PaymentRefund,
    Ride,
    User,
    VehicleCategory,
    WalletTransaction,
)
from backend.integrations.payments.provider import get_payment_provider

POSTGRES_TEST_URL = os.getenv("POSTGRES_TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not POSTGRES_TEST_URL or not POSTGRES_TEST_URL.startswith("postgresql"),
    reason="BLOCKED: POSTGRES_TEST_DATABASE_URL is not configured; PostgreSQL concurrency integration tests not executed.",
)


@pytest.mark.asyncio
async def test_postgres_launch_hardening_migration_pins_search_path_and_adds_indexes():
    """The production migration pins the immutable trigger and installs its hot-path indexes."""
    engine = create_async_engine(POSTGRES_TEST_URL, echo=False)
    try:
        async with engine.connect() as conn:
            trigger_config = (
                await conn.execute(text("""
                    SELECT p.proconfig
                    FROM pg_proc p
                    JOIN pg_namespace n ON n.oid = p.pronamespace
                    WHERE n.nspname = 'public'
                      AND p.proname = 'prevent_ride_commission_snapshot_mutation'
                """))
            ).scalar_one_or_none()
            assert trigger_config is not None
            assert "search_path=pg_catalog" in [
                str(value).replace(" ", "") for value in trigger_config
            ]

            indexes = (
                await conn.execute(text("""
                    SELECT
                        to_regclass('public.ix_payments_customer_id') IS NOT NULL,
                        to_regclass('public.ix_payments_driver_id') IS NOT NULL,
                        to_regclass('public.ix_geofence_zones_type_state_name_id') IS NOT NULL,
                        to_regclass('public.ix_payment_webhook_inbox_event_digest') IS NULL,
                        to_regclass('public.ix_ride_commission_snapshots_ride_id') IS NULL
                """))
            ).one()
            assert all(bool(value) for value in indexes)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_postgres_concurrent_duplicate_webhook_serializes_cleanly():
    """Verify PostgreSQL SELECT FOR UPDATE + uq_payment_webhook_inbox_event_digest serializes concurrent deliveries."""
    engine = create_async_engine(POSTGRES_TEST_URL, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    order_id = f"order_pg_{uuid.uuid4().hex[:10]}"
    pay_id = f"pay_pg_{uuid.uuid4().hex[:10]}"
    async with session_factory() as setup_db:
        user = User(phone_number=f"+9190{uuid.uuid4().hex[:8]}", full_name="PG Test", role="customer")
        setup_db.add(user)
        await setup_db.flush()
        user_id = user.id
        setup_db.add(
            Payment(
                user_id=user_id,
                amount_cents=50000,
                currency="INR",
                purpose="WALLET_TOPUP",
                status="CREATED",
                payment_method="RAZORPAY",
                provider_name="RAZORPAY",
                provider_order_id=order_id,
                idempotency_key=f"pg_{order_id}",
            )
        )
        await setup_db.commit()

    provider = get_payment_provider()
    orig_wh = provider.webhook_secret
    wh_secret = "whsec_pg_concurrent_2026"
    provider.webhook_secret = wh_secret

    try:
        raw_body = json.dumps({
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {
                        "id": pay_id,
                        "order_id": order_id,
                        "amount": 50000,
                        "currency": "INR",
                        "status": "captured",
                    }
                }
            },
        }).encode("utf-8")
        sig = hmac.new(wh_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()

        async def _worker():
            async with session_factory() as db:
                return await PaymentService(db).process_webhook(raw_body, sig)

        res_a, res_b = await asyncio.gather(_worker(), _worker())
        assert {res_a["status"], res_b["status"]} == {"SUCCESS", "ALREADY_PROCESSED"}

        async with session_factory() as verify_db:
            bal = await WalletService.get_balance(verify_db, user_id)
            assert bal["balance_cents"] == 50000
            txs = (
                await verify_db.execute(select(WalletTransaction).where(WalletTransaction.reference_id == pay_id))
            ).scalars().all()
            assert len(txs) == 1
    finally:
        provider.webhook_secret = orig_wh
        await engine.dispose()


@pytest.mark.asyncio
async def test_postgres_concurrent_identical_and_partial_refunds_enforce_invariants():
    """
    Verify on genuine PostgreSQL (with SELECT FOR UPDATE + DB leases + UNIQUE idempotency_key):
    1. Two concurrent identical refund requests with a 120-char idempotency_key trigger at most 1 gateway call.
    2. Two concurrent partial refunds totaling > payment.amount_cents only allow 1 within ceiling.
    """
    engine = create_async_engine(POSTGRES_TEST_URL, echo=False, pool_size=10, max_overflow=10)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    uid = None
    pay_idem_id = None
    pay_part_id = None
    async with session_factory() as db:
        u = User(phone_number=f"+9191{uuid.uuid4().hex[:8]}", full_name="PG Refund User", role="customer")
        db.add(u)
        await db.flush()
        uid = u.id

        await WalletService.credit_wallet(
            session=db,
            user_id=uid,
            amount_cents=100000,
            transaction_type="CREDIT",
            source="TOP_UP",
            reference_id=f"pg_ref_seed_{uuid.uuid4().hex[:8]}",
            description="PG concurrent refund seed",
            idempotency_key=f"pg_seed_{uuid.uuid4().hex[:16]}",
        )

        p_idem = Payment(
            user_id=uid,
            amount_cents=40000,
            currency="INR",
            purpose="WALLET_TOPUP",
            status="CAPTURED",
            payment_method="RAZORPAY",
            provider_name="RAZORPAY",
            provider_order_id=f"order_pg_i_{uuid.uuid4().hex[:8]}",
            provider_payment_id=f"pay_pg_i_{uuid.uuid4().hex[:8]}",
            idempotency_key=f"pg_pay_i_{uuid.uuid4().hex[:12]}",
        )
        p_part = Payment(
            user_id=uid,
            amount_cents=50000,
            currency="INR",
            purpose="WALLET_TOPUP",
            status="CAPTURED",
            payment_method="RAZORPAY",
            provider_name="RAZORPAY",
            provider_order_id=f"order_pg_p_{uuid.uuid4().hex[:8]}",
            provider_payment_id=f"pay_pg_p_{uuid.uuid4().hex[:8]}",
            idempotency_key=f"pg_pay_p_{uuid.uuid4().hex[:12]}",
        )
        db.add_all([p_idem, p_part])
        await db.flush()
        pay_idem_id = p_idem.id
        pay_part_id = p_part.id
        await db.commit()

    provider = get_payment_provider()
    long_idem_120 = f"pg_long_refund_key_{uuid.uuid4().hex[:10]}_" + ("a" * 90)
    assert len(long_idem_120) == 120

    gw_idem_calls = 0

    async def _slow_pg_idem_refund(**kwargs):
        nonlocal gw_idem_calls
        gw_idem_calls += 1
        await asyncio.sleep(0.08)
        return {"id": f"rfnd_pg_idem_{gw_idem_calls}_{uuid.uuid4().hex[:6]}", "amount": kwargs["amount_cents"], "status": "processed", "acquirer_data": {}}

    async def _worker_idem():
        async with session_factory() as s:
            return await SettlementAdvancedService(s).create_refund(
                payment_id=pay_idem_id,
                amount_cents=20000,
                reason="PG concurrent identical refund",
                is_partial=True,
                idempotency_key=long_idem_120,
            )

    with patch.object(provider, "create_refund", side_effect=_slow_pg_idem_refund):
        res1, res2 = await asyncio.gather(_worker_idem(), _worker_idem())

    assert gw_idem_calls == 1, f"Expected single Razorpay refund call for concurrent identical key, got {gw_idem_calls}"
    assert res1["internal_refund_id"] == res2["internal_refund_id"]
    assert res1["refund_id"] == res2["refund_id"]

    # Concurrent partial refunds: two 35,000 paise refunds on 50,000 paise payment
    gw_part_calls = 0

    async def _slow_pg_part_refund(**kwargs):
        nonlocal gw_part_calls
        gw_part_calls += 1
        n = gw_part_calls
        await asyncio.sleep(0.08)
        return {"id": f"rfnd_pg_part_{n}_{uuid.uuid4().hex[:6]}", "amount": kwargs["amount_cents"], "status": "processed", "acquirer_data": {}}

    async def _worker_part():
        async with session_factory() as s:
            try:
                return await SettlementAdvancedService(s).create_refund(
                    payment_id=pay_part_id,
                    amount_cents=35000,
                    reason="PG concurrent partial refund",
                    is_partial=True,
                )
            except HTTPException as exc:
                return {"error_status": exc.status_code}

    with patch.object(provider, "create_refund", side_effect=_slow_pg_part_refund):
        p1, p2 = await asyncio.gather(_worker_part(), _worker_part())

    outcomes = [p1, p2]
    assert gw_part_calls == 1
    assert sum(1 for o in outcomes if o.get("status") == "PROCESSED") == 1
    assert sum(1 for o in outcomes if o.get("error_status") in {400, 409}) == 1

    async with session_factory() as check_db:
        refreshed_part = (await check_db.execute(select(Payment).where(Payment.id == pay_part_id))).scalar_one()
        assert refreshed_part.refunded_amount_cents == 35000
        processed_refund = (
            await check_db.execute(
                select(PaymentRefund).where(PaymentRefund.payment_id == pay_part_id)
            )
        ).scalar_one()
        assert processed_refund.status == "PROCESSED"
        assert processed_refund.provider_refund_id
        assert processed_refund.provider_refund_id.startswith("rfnd_pg_part_")
        assert processed_refund.arn_reference == processed_refund.provider_refund_id
        assert processed_refund.raw_gateway_amount_cents == 35000

    await engine.dispose()


@pytest.mark.asyncio
async def test_postgres_concurrent_order_creation_leases_multi_instance():
    """Verify PostgreSQL atomic order lease prevents duplicate gateway orders across concurrent instances."""
    engine = create_async_engine(POSTGRES_TEST_URL, echo=False, pool_size=10, max_overflow=10)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    uid = None
    ride_id = None
    async with session_factory() as db:
        u = User(phone_number=f"+9192{uuid.uuid4().hex[:8]}", full_name="PG Order User", role="customer")
        db.add(u)
        await db.flush()
        uid = u.id
        cust = CustomerProfile(user_id=uid, preferred_payment_method="RAZORPAY", rating_average=5.0, rating_count=0)
        db.add(cust)
        await db.flush()
        cat = VehicleCategory(code=f"PG_{uuid.uuid4().hex[:6]}", name="PG EV", description="PG", capacity=3, is_active=True)
        db.add(cat)
        await db.flush()
        fr = FareRule(category_id=cat.id, city_code="DELHI_NCR", base_fare_cents=2500, per_km_cents=900, per_minute_cents=200, minimum_fare_cents=4000, is_active=True)
        db.add(fr)
        await db.flush()
        ride = Ride(
            customer_id=cust.id,
            vehicle_category_id=cat.id,
            fare_rule_id=fr.id,
            pickup_latitude=28.61,
            pickup_longitude=77.20,
            destination_latitude=28.63,
            destination_longitude=77.22,
            pickup_address="PG Start",
            destination_address="PG End",
            start_otp="1111",
            estimated_distance_km=4.0,
            estimated_duration_minutes=12.0,
            estimated_fare_cents=18000,
            final_fare_cents=18000,
            payment_method="RAZORPAY",
            status="COMPLETED",
        )
        db.add(ride)
        await db.commit()
        ride_id = ride.id

    provider = get_payment_provider()
    calls = 0

    async def _slow_order(**kwargs):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.1)
        return {"id": f"order_pg_lease_{calls}_{uuid.uuid4().hex[:6]}", "amount": kwargs["amount_cents"], "currency": "INR", "receipt": kwargs["receipt"], "status": "created"}

    async def _worker(idem: str):
        async with session_factory() as s:
            return await PaymentService(s).create_payment_intent(uid, ride_id, idem)

    with patch.object(provider, "create_razorpay_order", side_effect=_slow_order):
        o1, o2 = await asyncio.gather(_worker(f"pg_k1_{uuid.uuid4().hex[:8]}"), _worker(f"pg_k2_{uuid.uuid4().hex[:8]}"))

    assert calls == 1
    assert o1["order_id"] == o2["order_id"]

    await engine.dispose()


@pytest.mark.asyncio
async def test_postgres_concurrent_driver_payout_and_commission_settlement_invariants():
    """
    Verify on genuine PostgreSQL (SELECT FOR UPDATE + UNIQUE idempotency_key + RESTRICT FK):
    1. Two concurrent payout requests exceeding remaining withdrawable balance only allow 1.
    2. Duplicate idempotency_key returns the existing payout without double settlement/hold.
    3. Deleting a driver profile with DriverCommissionSettlement history is blocked by RESTRICT FK.
    """
    from sqlalchemy.exc import IntegrityError
    from backend.application.services.commission_service import CommissionService
    from backend.application.services.dispatch_advanced_service import DispatchAdvancedService
    from backend.domain.models import (
        DriverCommissionSettlement,
        DriverLedgerEntry,
        DriverPayoutAccount,
        DriverPayoutRequest,
        DriverProfile,
        DriverWallet,
    )

    engine = create_async_engine(POSTGRES_TEST_URL, echo=False, pool_size=10, max_overflow=10)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    driver_id = None
    driver_user_id = None
    account_id = None
    async with session_factory() as db:
        u = User(phone_number=f"+9193{uuid.uuid4().hex[:8]}", full_name="PG Payout Driver", role="driver")
        db.add(u)
        await db.flush()
        driver_user_id = u.id
        drv = DriverProfile(user_id=u.id, license_number=f"DL-PG-{uuid.uuid4().hex[:8]}", approval_status="APPROVED")
        db.add(drv)
        await db.flush()
        driver_id = drv.id
        db.add(DriverWallet(driver_id=driver_id, balance_cents=100000, currency="INR"))
        db.add(
            DriverLedgerEntry(
                driver_id=driver_id,
                entry_type="DEBIT",
                category="COMMISSION_PAYABLE",
                amount_cents=-20000,
                balance_after_cents=100000,
                reference_id=f"pg_ride_{uuid.uuid4().hex[:8]}",
                description="PG deferred commission",
            )
        )
        from backend.infrastructure.security.payout_encryption import encrypt_payout_destination
        acct = DriverPayoutAccount(
            driver_id=driver_id,
            account_type="BANK_ACCOUNT",
            bank_name="HDFC Bank",
            account_number_mask="******9988",
            account_number_encrypted=encrypt_payout_destination("998877669988"),
            ifsc_code="HDFC0001234",
            beneficiary_name="PG Payout Driver",
            verification_status="VERIFIED",
            verification_method="MANUAL_ADMIN_REVIEW",
            verified_by=u.id,
            penny_drop_reference="PG-ADMIN-VER-001",
            is_primary=True,
        )
        db.add(acct)
        await db.commit()
        account_id = acct.id

    async def _attempt_payout(idem_key: str):
        async with session_factory() as s:
            try:
                p = await DispatchAdvancedService.request_payout(
                    session=s,
                    driver_id_or_user_id=driver_id,
                    amount_cents=60000,
                    payout_account_id=account_id,
                    idempotency_key=idem_key,
                )
                await s.commit()
                return ("ok", p.id)
            except HTTPException as exc:
                await s.rollback()
                return ("err", exc.status_code)

    k1 = f"pg_payout_1_{uuid.uuid4().hex[:10]}"
    k2 = f"pg_payout_2_{uuid.uuid4().hex[:10]}"
    r1, r2 = await asyncio.gather(
        _attempt_payout(k1),
        _attempt_payout(k2),
    )
    assert sorted([r1[0], r2[0]]) == ["err", "ok"]
    winning_key, winning_id = (k1, r1[1]) if r1[0] == "ok" else (k2, r2[1])

    # Duplicate idempotency_key returns existing payout without double settlement/hold
    dup_status, dup_id = await _attempt_payout(winning_key)
    assert dup_status == "ok"
    assert dup_id == winning_id

    async with session_factory() as check_db:
        w = (await check_db.execute(select(DriverWallet).where(DriverWallet.driver_id == driver_id))).scalar_one()
        assert w.balance_cents == 20000  # 100000 - 20000 commission - 60000 hold
        assert await CommissionService.get_driver_commission_outstanding_cents(check_db, driver_id) == 0
        settlements = (
            await check_db.execute(
                select(DriverCommissionSettlement).where(DriverCommissionSettlement.driver_id == driver_id)
            )
        ).scalars().all()
        assert len(settlements) == 1

        # RESTRICT FK must prevent deleting driver with settlement history at the DB level
        from sqlalchemy import delete as sa_delete
        with pytest.raises(IntegrityError):
            await check_db.execute(sa_delete(DriverProfile).where(DriverProfile.id == driver_id))
        await check_db.rollback()

        # Rejecting the payout reverses ONLY the payout hold (60000); commission settlement (20000) stays intact
        from backend.application.services.admin_advanced_service import AdminAdvancedService
        rejected = await AdminAdvancedService.reject_payout(
            session=check_db,
            payout_id=winning_id,
            admin_user_id=driver_user_id,
            rejection_reason="PG concurrency test rejection",
        )
        await check_db.commit()
        assert rejected.status == "REJECTED"
        w_after_reject = (await check_db.execute(select(DriverWallet).where(DriverWallet.driver_id == driver_id))).scalar_one()
        assert w_after_reject.balance_cents == 80000
        assert await CommissionService.get_driver_commission_outstanding_cents(check_db, driver_id) == 0
        settlements_after = (
            await check_db.execute(
                select(DriverCommissionSettlement).where(DriverCommissionSettlement.driver_id == driver_id)
            )
        ).scalars().all()
        assert len(settlements_after) == 1

    # 4. Concurrent manual confirmation & concurrent webhook callbacks on PostgreSQL
    from backend.application.services.payout_execution_service import PayoutExecutionService
    k3 = f"pg_payout_3_{uuid.uuid4().hex[:10]}"
    st3, pid3 = await _attempt_payout(k3)
    assert st3 == "ok"

    pg_initiator_admin_id = None
    pg_confirmer_admin_id = None
    async with session_factory() as prep_db:
        pg_initiator = User(
            phone_number=f"+9194{uuid.uuid4().hex[:8]}",
            full_name="PG Payout Initiator",
            role="admin",
            is_active=True,
            is_verified=True,
        )
        pg_confirmer = User(
            phone_number=f"+9195{uuid.uuid4().hex[:8]}",
            full_name="PG Payout Independent Confirmer",
            role="admin",
            is_active=True,
            is_verified=True,
        )
        prep_db.add_all([pg_initiator, pg_confirmer])
        await prep_db.flush()
        pg_initiator_admin_id = pg_initiator.id
        pg_confirmer_admin_id = pg_confirmer.id
        await AdminAdvancedService.approve_payout(prep_db, pid3, pg_initiator_admin_id)
        await PayoutExecutionService.initiate_manual_transfer(
            prep_db,
            payout_id=pid3,
            admin_user_id=pg_initiator_admin_id,
            settlement_reference=f"PG-UTR-{uuid.uuid4().hex[:10].upper()}",
            evidence_notes="PostgreSQL integration fixture bank transfer proof reference PG-BANK-STMT-001",
        )
        await prep_db.commit()

    async def _confirm_worker():
        async with session_factory() as s:
            try:
                p = await PayoutExecutionService.confirm_manual_transfer(
                    s,
                    payout_id=pid3,
                    admin_user_id=pg_confirmer_admin_id,
                    confirmation_notes="Independent PostgreSQL fixture review of bank statement and UTR",
                )
                await s.commit()
                return ("ok", p.status)
            except HTTPException as exc:
                await s.rollback()
                return ("err", exc.status_code)

    c1, c2 = await asyncio.gather(_confirm_worker(), _confirm_worker())
    assert sorted([c1[0], c2[0]]) == ["err", "ok"]

    async with session_factory() as final_db:
        inv = await PayoutExecutionService.reconcile_payout_invariants(final_db, pid3)
        assert inv["is_balanced"] is True
        assert inv["status"] == "PAID"

    await engine.dispose()


@pytest.mark.asyncio
async def test_postgres_concurrent_ride_booking_idempotency_returns_one_ride():
    """Verify the ride API converges concurrent same-key requests using independent PostgreSQL sessions."""
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    from httpx import ASGITransport, AsyncClient

    from backend.api.deps import get_current_customer
    from backend.application.services.ride_service import RideService
    from backend.infrastructure.database.session import get_db
    from backend.main import app

    engine = create_async_engine(
        POSTGRES_TEST_URL,
        echo=False,
        pool_size=10,
        max_overflow=10,
    )
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        session_factory = async_sessionmaker(engine, expire_on_commit=False)

        customer_user_id = None
        category_id = None
        estimate_id = str(uuid.uuid4())
        booking_key = f"pg-ride-idem-{uuid.uuid4().hex}"

        # Use a small, isolated service polygon so this test does not depend on
        # any globally seeded city or service-area configuration in the DB.
        center_lat = -70.0 + (uuid.uuid4().int % 20000) / 1000.0
        center_lng = -170.0 + (uuid.uuid4().int % 300000) / 1000.0
        pickup_lat, pickup_lng = center_lat, center_lng
        destination_lat, destination_lng = center_lat + 0.01, center_lng + 0.01

        async with session_factory() as setup_db:
            customer = User(
                phone_number=f"+9196{uuid.uuid4().hex[:8]}",
                full_name="PG Ride Idempotency Customer",
                role="customer",
                is_active=True,
                is_verified=True,
            )
            category = VehicleCategory(
                code=f"PG_IDEM_{uuid.uuid4().hex[:12].upper()}",
                name="PostgreSQL Idempotency Auto",
                is_active=True,
            )
            setup_db.add_all([customer, category])
            await setup_db.flush()

            customer_user_id = customer.id
            category_id = category.id
            setup_db.add(CustomerProfile(user_id=customer.id))

            fare_rule = FareRule(
                category_id=category.id,
                city_code="PG_IDEM_TEST",
                version=1,
                base_fare_cents=2500,
                per_km_cents=800,
                per_minute_cents=100,
                minimum_fare_cents=2500,
                is_active=True,
            )
            setup_db.add(fare_rule)
            await setup_db.flush()

            setup_db.add_all([
                FareEstimate(
                    id=estimate_id,
                    category_id=category.id,
                    fare_rule_id=fare_rule.id,
                    pickup_latitude=pickup_lat,
                    pickup_longitude=pickup_lng,
                    destination_latitude=destination_lat,
                    destination_longitude=destination_lng,
                    distance_km=2.0,
                    estimated_duration_minutes=8.0,
                    estimated_fare_cents=2500,
                    expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
                ),
                GeofenceZone(
                    name=f"PG ride idempotency area {booking_key[-12:]}",
                    city_code="PG_IDEM_TEST",
                    zone_type="SERVICE_AREA",
                    coordinates_json=json.dumps([
                        {"lat": center_lat - 0.1, "lng": center_lng - 0.1},
                        {"lat": center_lat + 0.1, "lng": center_lng - 0.1},
                        {"lat": center_lat + 0.1, "lng": center_lng + 0.1},
                        {"lat": center_lat - 0.1, "lng": center_lng + 0.1},
                    ]),
                    is_active=True,
                ),
            ])
            await setup_db.commit()

        async def override_customer():
            return SimpleNamespace(id=customer_user_id)

        async def override_db():
            async with session_factory() as request_db:
                yield request_db

        previous_overrides = app.dependency_overrides.copy()
        app.dependency_overrides[get_current_customer] = override_customer
        app.dependency_overrides[get_db] = override_db

        # Force both requests past the route's initial idempotency lookup before
        # either enters RideService. This exercises the unique-constraint race,
        # rather than merely checking two sequential replay requests.
        arrivals = 0
        both_arrived = asyncio.Event()
        arrivals_lock = asyncio.Lock()
        original_create = RideService.create_ride_request

        async def synchronize_service_entry(self, *args, **kwargs):
            nonlocal arrivals
            async with arrivals_lock:
                arrivals += 1
                if arrivals == 2:
                    both_arrived.set()
            await asyncio.wait_for(both_arrived.wait(), timeout=15)
            return await original_create(self, *args, **kwargs)

        payload = {
            "estimate_id": estimate_id,
            "category_id": category_id,
            "pickup_address": "PostgreSQL idempotency test pickup",
            "destination_address": "PostgreSQL idempotency test destination",
            "pickup_latitude": pickup_lat,
            "pickup_longitude": pickup_lng,
            "destination_latitude": destination_lat,
            "destination_longitude": destination_lng,
            "payment_method": "UPI",
        }
        headers = {"Idempotency-Key": booking_key}

        try:
            # This test validates PostgreSQL idempotency and must not depend on a
            # separately provisioned Valhalla endpoint. Supply a verified,
            # vehicle-matched road-route response at the routing boundary; the
            # production booking guard remains fail-closed when no route exists.
            with patch(
                "backend.application.services.mapbox_modular_services.MapRoutingService.calculate_route",
                new=AsyncMock(return_value={
                    "success": True,
                    "provider": "VALHALLA_OSM_E_RICKSHAW",
                    "vehicle_class": "e_rickshaw",
                    "distance_km": 2.0,
                    "duration_minutes": 8.0,
                    "polyline": "postgres-idempotency-verified-route",
                    "points": [
                        {"latitude": pickup_lat, "longitude": pickup_lng},
                        {"latitude": destination_lat, "longitude": destination_lng},
                    ],
                    "steps": [],
                }),
            ), patch.object(
                RideService,
                "create_ride_request",
                new=synchronize_service_entry,
            ):
                transport = ASGITransport(app=app)
                async with AsyncClient(transport=transport, base_url="http://test") as client:
                    responses = await asyncio.gather(
                        client.post("/api/v1/rides/request", json=payload, headers=headers),
                        client.post("/api/v1/rides/request", json=payload, headers=headers),
                    )

            assert arrivals == 2
            assert all(response.status_code == 200 for response in responses), [
                response.text for response in responses
            ]
            response_data = [response.json() for response in responses]
            ride_ids = {data["ride_id"] for data in response_data}
            assert len(ride_ids) == 1
            assert sorted(bool(data.get("idempotent_replay")) for data in response_data) == [False, True]

            async with session_factory() as verify_db:
                customer_profile_id = (
                    await verify_db.execute(
                        select(CustomerProfile.id).where(
                            CustomerProfile.user_id == customer_user_id
                        )
                    )
                ).scalar_one()
                rows = (
                    await verify_db.execute(
                        select(Ride).where(
                            Ride.customer_id == customer_profile_id,
                            Ride.booking_idempotency_key == booking_key,
                        )
                    )
                ).scalars().all()
                assert len(rows) == 1
                assert rows[0].id == ride_ids.pop()
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(previous_overrides)
    finally:
        await engine.dispose()

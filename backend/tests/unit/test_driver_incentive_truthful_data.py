"""Regression tests for database-backed driver incentive eligibility and history."""

import uuid

import pytest
from sqlalchemy import func, select

from backend.application.services.driver_financial_service import DriverFinancialService
from backend.domain.models import (
    DriverIncentiveProgress,
    DriverProfile,
    User,
)


@pytest.mark.asyncio
async def test_incentive_overview_does_not_seed_fake_quests_or_bonus_history(db_session):
    suffix = uuid.uuid4().hex[:10]
    user = User(
        phone_number=f"+9198{suffix[:8]}",
        full_name="Incentive Test Driver",
        role="driver",
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    driver = DriverProfile(
        user_id=user.id,
        license_number=f"DL-INC-{suffix}",
        approval_status="APPROVED",
        rating_average=None,
        rating_count=0,
        total_trips=0,
    )
    db_session.add(driver)
    await db_session.commit()

    service = DriverFinancialService(db_session)
    result = await service.get_incentive_overview(driver.id)

    assert result["active_milestones"] == []
    assert result["bonus_history"] == []
    assert result["overall_incentive_eligibility"] is False

    checks = {item["criterion"]: item for item in result["eligibility_checklist"]}
    assert checks["Minimum Rating Average"]["actual"] == "Not rated"
    assert checks["Minimum Rating Average"]["passed"] is False
    assert checks["Offer Acceptance Rate"]["actual"] == "Not available"
    assert checks["Offer Acceptance Rate"]["passed"] is False
    assert checks["Driver Cancellation Rate"]["actual"] == "Not available"
    assert checks["Driver Cancellation Rate"]["passed"] is False
    assert checks["Active Safety Violations"]["actual"] == "0"
    assert checks["Vehicle Cleanliness Score"]["actual"] == "Not available"
    assert checks["Vehicle Cleanliness Score"]["passed"] is False

    seeded_count = int((await db_session.execute(
        select(func.count(DriverIncentiveProgress.id)).where(
            DriverIncentiveProgress.driver_id == driver.id
        )
    )).scalar_one() or 0)
    assert seeded_count == 0


@pytest.mark.asyncio
async def test_daily_incentive_settlement_uses_ride_requested_at_when_completion_time_is_missing(
    db_session, customer_user
):
    from datetime import datetime, timezone

    from backend.application.services.driver_incentive_service import DriverIncentiveService
    from backend.domain.models import (
        CustomerProfile, DriverDailyTarget, DriverLedgerEntry, DriverProfile,
        FareRule, Ride, User, VehicleCategory,
    )

    suffix = uuid.uuid4().hex[:10]
    driver_user = User(
        phone_number=f"+9197{suffix[:8]}",
        full_name="Incentive Settlement Driver",
        role="driver",
        is_active=True,
    )
    db_session.add(driver_user)
    await db_session.flush()
    driver = DriverProfile(
        user_id=driver_user.id,
        license_number=f"DL-INC-SETTLE-{suffix}",
        approval_status="APPROVED",
    )
    db_session.add(driver)
    await db_session.flush()

    customer = (
        await db_session.execute(
            select(CustomerProfile).where(CustomerProfile.user_id == customer_user.id)
        )
    ).scalar_one()
    category = (await db_session.execute(select(VehicleCategory))).scalars().first()
    fare_rule = (
        await db_session.execute(select(FareRule).where(FareRule.category_id == category.id))
    ).scalars().first()

    target_date = "2026-12-01"
    db_session.add(DriverDailyTarget(
        driver_id=driver.id,
        target_date=target_date,
        target_trips=1,
        target_earnings_cents=0,
        bonus_incentive_cents=2500,
        is_achieved=False,
    ))
    db_session.add(Ride(
        customer_id=customer.id,
        assigned_driver_id=driver.id,
        vehicle_category_id=category.id,
        fare_rule_id=fare_rule.id,
        status="COMPLETED",
        pickup_address="Patna Junction",
        pickup_latitude=25.61,
        pickup_longitude=85.12,
        destination_address="Gandhi Maidan",
        destination_latitude=25.62,
        destination_longitude=85.11,
        start_otp="1234",
        estimated_distance_km=3.0,
        estimated_duration_minutes=12.0,
        estimated_fare_cents=9000,
        requested_at=datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc),
        completed_at=None,
    ))
    await db_session.commit()

    result = await DriverIncentiveService(db_session).settle_daily_targets(date_override=target_date)

    assert result == {
        "target_date": target_date,
        "drivers_awarded": 1,
        "total_bonus_credited_cents": 2500,
    }
    ledger_entries = (
        await db_session.execute(
            select(DriverLedgerEntry).where(
                DriverLedgerEntry.driver_id == driver.id,
                DriverLedgerEntry.category == "INCENTIVE_BONUS",
            )
        )
    ).scalars().all()
    assert len(ledger_entries) == 1
    assert ledger_entries[0].amount_cents == 2500
    assert ledger_entries[0].reference_id == f"incentive:daily:{driver.id}:{target_date}"

    retry_result = await DriverIncentiveService(db_session).settle_daily_targets(date_override=target_date)
    assert retry_result["drivers_awarded"] == 0
    assert (
        await db_session.execute(
            select(func.count(DriverLedgerEntry.id)).where(
                DriverLedgerEntry.driver_id == driver.id,
                DriverLedgerEntry.category == "INCENTIVE_BONUS",
            )
        )
    ).scalar_one() == 1

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.application.services.notification_service import NotificationService


@pytest.mark.asyncio
async def test_deliver_now_claims_one_notification_and_sends_without_waiting_for_worker():
    row = type(
        "NotificationRow",
        (),
        {
            "id": "notification-1",
            "delivery_status": "QUEUED",
            "next_attempt_at": None,
            "scheduled_at": None,
        },
    )()
    result = MagicMock()
    result.scalar_one_or_none.return_value = row
    db = MagicMock()
    db.execute = AsyncMock(return_value=result)
    db.commit = AsyncMock()

    service = NotificationService(db)

    async def deliver(target, now, *, ignore_quiet_hours=False):
        assert target is row
        assert ignore_quiet_hours is True
        target.delivery_status = "DELIVERED"

    service._deliver = AsyncMock(side_effect=deliver)

    delivered = await service.deliver_now("notification-1", ignore_quiet_hours=True)

    assert delivered is True
    service._deliver.assert_awaited_once()
    db.commit.assert_awaited_once()



@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event_type", "expected_status"),
    [("DISPATCH_OFFER", "RETRY"), ("RIDE_UPDATE", "IN_APP_ONLY")],
)
async def test_missing_push_token_retries_only_dispatch_offers(event_type, expected_status):
    now = datetime.now(timezone.utc)
    row = SimpleNamespace(
        id="notification-no-token",
        user_id="driver-user",
        event_type=event_type,
        critical=True,
        data_json=json.dumps({"expires_at": (now + timedelta(minutes=1)).isoformat()}),
        attempt_count=0,
        last_attempt_at=None,
        delivery_status="QUEUED",
        sent_at=None,
        last_error=None,
        next_attempt_at=None,
        action_url=None,
    )
    token_result = MagicMock()
    token_result.scalars.return_value.all.return_value = []
    db = MagicMock()
    db.scalar = AsyncMock(return_value=0)
    db.execute = AsyncMock(return_value=token_result)
    db.add = MagicMock()

    service = NotificationService(db)
    service.get_or_create_settings = AsyncMock(
        return_value=SimpleNamespace(push_enabled=True, email_enabled=False, sms_enabled=False)
    )

    await service._deliver(row, now)

    assert row.delivery_status == expected_status
    if event_type == "DISPATCH_OFFER":
        assert row.next_attempt_at is not None
        assert now < row.next_attempt_at <= now + timedelta(seconds=15)
        assert "dispatch offer will retry" in row.last_error
    else:
        assert row.sent_at == now
        assert row.next_attempt_at is None
        assert row.last_error is None

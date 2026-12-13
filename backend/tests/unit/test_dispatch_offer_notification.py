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

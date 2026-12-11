import uuid
from unittest.mock import AsyncMock

import pytest

from backend.api.routes.health import operational_metrics
from backend.domain.models import User
from backend.infrastructure.cache.redis_client import redis_client


@pytest.mark.asyncio
async def test_admin_health_metrics_exposes_safe_payment_readiness(db_session, monkeypatch):
    admin = User(
        phone_number=f"+919{uuid.uuid4().int % 1_000_000_000:09d}",
        full_name="Payment Health Admin",
        role="admin",
        is_active=True,
        is_verified=True,
    )
    db_session.add(admin)
    await db_session.commit()
    monkeypatch.setattr(
        redis_client,
        "health_check",
        AsyncMock(return_value={"status": "HEALTHY", "backend": "test", "latency_ms": 0.1}),
    )

    result = await operational_metrics(admin=admin, db=db_session)
    payment = result["payments"]

    assert payment["provider"] == "RAZORPAY"
    assert payment["mode"] in {"LIVE", "TEST", "UNKNOWN"}
    assert "provider_credentials_configured" in payment
    assert "webhook_secret_configured" in payment
    assert "webhook_events_last_24h" in payment
    assert payment["live_transaction_verification_required"] is True
    assert "key_id" not in payment
    assert "key_secret" not in payment
    assert "webhook_secret" not in payment

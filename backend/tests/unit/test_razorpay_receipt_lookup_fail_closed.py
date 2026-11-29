import pytest
import httpx
from types import SimpleNamespace
from fastapi import HTTPException

from backend.integrations.payments.provider import RazorpayPaymentProvider
from backend.application.services.payment_service import PaymentService


class _FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {"items": []}

    def json(self):
        return self._payload


class _FakeAsyncClient:
    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, *args, **kwargs):
        return self.response


@pytest.mark.asyncio
async def test_receipt_lookup_rejects_missing_gateway_credentials():
    provider = RazorpayPaymentProvider("", "", "")

    with pytest.raises(HTTPException) as exc:
        await provider.fetch_orders_by_receipt("receipt-123")

    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_receipt_lookup_does_not_turn_gateway_error_into_empty_result(monkeypatch):
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda: _FakeAsyncClient(_FakeResponse(status_code=429)),
    )
    provider = RazorpayPaymentProvider("rzp_test_key", "secret", "")

    with pytest.raises(HTTPException) as exc:
        await provider.fetch_orders_by_receipt("receipt-123")

    assert exc.value.status_code == 503
    assert "do not create a replacement order" in exc.value.detail


@pytest.mark.asyncio
async def test_uncertain_order_attempt_blocks_new_order_when_receipt_lookup_fails(monkeypatch):
    class _Scalars:
        def all(self):
            return [SimpleNamespace(
                id="attempt-1",
                status="UNCERTAIN",
                amount_cents=15000,
                receipt="receipt-123",
                created_at=None,
            )]

    class _Result:
        def scalars(self):
            return _Scalars()

    class _DB:
        async def execute(self, statement):
            return _Result()

    class _Provider:
        async def fetch_orders_by_receipt(self, receipt):
            raise HTTPException(status_code=503, detail="Gateway lookup unavailable")

    monkeypatch.setattr(
        "backend.application.services.payment_service.get_payment_provider",
        lambda: _Provider(),
    )
    service = PaymentService(_DB())

    with pytest.raises(HTTPException) as exc:
        await service._reconcile_uncertain_attempts(
            payment=SimpleNamespace(id="payment-1"),
            amount_cents=15000,
            currency="INR",
            fallback_receipt="receipt-123",
        )

    assert exc.value.status_code == 503
    assert "Unable to verify the previous Razorpay order attempt" in exc.value.detail
    assert "no replacement order was created" in exc.value.detail.lower()


@pytest.mark.asyncio
async def test_uncertain_order_attempt_blocks_replacement_during_eventual_consistency_window(monkeypatch):
    class _Scalars:
        def all(self):
            from datetime import datetime, timezone
            return [SimpleNamespace(
                id="attempt-2",
                status="UNCERTAIN",
                amount_cents=15000,
                receipt="receipt-456",
                created_at=datetime.now(timezone.utc),
            )]

    class _Result:
        def scalars(self):
            return _Scalars()

    class _DB:
        async def execute(self, statement):
            return _Result()

    class _Provider:
        async def fetch_orders_by_receipt(self, receipt):
            return {"items": []}

    monkeypatch.setattr(
        "backend.application.services.payment_service.get_payment_provider",
        lambda: _Provider(),
    )
    service = PaymentService(_DB())

    with pytest.raises(HTTPException) as exc:
        await service._reconcile_uncertain_attempts(
            payment=SimpleNamespace(id="payment-2"),
            amount_cents=15000,
            currency="INR",
            fallback_receipt="receipt-456",
        )

    assert exc.value.status_code == 409
    assert "recovery window" in exc.value.detail
    assert "no replacement order was created" in exc.value.detail.lower()

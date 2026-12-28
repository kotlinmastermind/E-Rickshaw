"""
Comprehensive tests for Razorpay Wallet Top-up signature verification & payment recovery:
- Correct signature credits exact ₹250 (25000 paise) once
- Wrong API Secret & Webhook-Secret-as-Key-Secret rejected fail-closed
- Whitespace normalization & dynamic credential refresh (no stale cached provider)
- Test/Live credential & order mode mismatch rejected
- Incorrect Order ID & Incorrect Payment ID rejected
- Duplicate verification returns ALREADY_PROCESSED with zero duplicate credit
- Captured payment recovery via /api/v1/wallets/topup/reconcile & PaymentService.reconcile_payment_from_gateway
- Wallet ledger strictly enforces exactly-once credit without creating extra Payment rows
"""
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, func

from backend.main import app
from backend.core.config import Settings, settings
from backend.domain.models import Payment, User, CustomerProfile, Wallet, WalletTransaction, Session
from backend.infrastructure.security.crypto import create_jwt_token
from backend.integrations.payments.provider import get_payment_provider
from backend.application.services.payment_service import PaymentService

LIVE_RAZORPAY_KEY_ID = "rzp_" + "live_" + "fixture_key_id"
LIVE_RAZORPAY_KEY_SECRET = "local-test-live-secret-not-a-real-credential"

KEY_ID_TEST = "rzp_test_walletfix12345"
KEY_SECRET_TEST = "key_secret_for_wallet_fix_123456"
WRONG_KEY_SECRET = "wrong_secret_value_for_wallet_fix_999"
WEBHOOK_SECRET_TEST = "webhook_secret_distinct_12345678"


def _sign(order_id: str, payment_id: str, secret: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        f"{order_id}|{payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


async def _create_customer_and_headers(db_session):
    uid = uuid.uuid4().hex[:6]
    user = User(
        phone_number=f"+91979{uid}01",
        full_name="Wallet Recovery Rider",
        role="customer",
        is_active=True,
        is_verified=True,
    )
    db_session.add(user)
    await db_session.flush()
    prof = CustomerProfile(user_id=user.id)
    sess = Session(
        id=str(uuid.uuid4()),
        user_id=user.id,
        token_hash=hashlib.sha256(str(uuid.uuid4()).encode()).hexdigest(),
        is_revoked=False,
        mfa_verified=True,
        expires_at=datetime.now(timezone.utc) + timedelta(days=1),
    )
    db_session.add_all([prof, sess])
    await db_session.commit()
    token = create_jwt_token(user_id=user.id, role="customer", session_id=sess.id)
    return user, {"Authorization": f"Bearer {token}"}


@pytest.fixture(autouse=True)
def _razorpay_test_creds(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setattr(settings, "RAZORPAY_KEY_ID", KEY_ID_TEST)
    monkeypatch.setattr(settings, "RAZORPAY_KEY_SECRET", KEY_SECRET_TEST)
    monkeypatch.setattr(settings, "RAZORPAY_WEBHOOK_SECRET", WEBHOOK_SECRET_TEST)
    monkeypatch.setattr(settings, "RAZORPAY_MERCHANT_ACCOUNT_ID", "acc_TestRzpWallet01")
    get_payment_provider()


@pytest.mark.asyncio
async def test_wallet_topup_250_valid_signature_and_duplicate_idempotency(db_session):
    user, headers = await _create_customer_and_headers(db_session)
    order_id = f"order_{uuid.uuid4().hex[:14]}"
    pay_id = f"pay_{uuid.uuid4().hex[:14]}"

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with patch.object(get_payment_provider(), "create_razorpay_order", new=AsyncMock(return_value={"id": order_id, "amount": 25000, "currency": "INR", "status": "created"})):
            create_res = await client.post(
                "/api/v1/wallets/topup/create-order",
                headers=headers,
                json={"amount_cents": 25000, "currency": "INR", "idempotency_key": f"topup_{uuid.uuid4().hex[:12]}"},
            )
        assert create_res.status_code == 200
        assert create_res.json()["order_id"] == order_id
        assert create_res.json()["key_id"] == KEY_ID_TEST

        sig = _sign(order_id, pay_id, KEY_SECRET_TEST)
        gw_payload = {
            "id": pay_id,
            "order_id": order_id,
            "amount": 25000,
            "currency": "INR",
            "status": "captured",
            "account_id": "acc_TestRzpWallet01",
        }
        with patch.object(get_payment_provider(), "fetch_payment", new=AsyncMock(return_value=gw_payload)):
            v1 = await client.post(
                "/api/v1/wallets/topup/verify",
                headers=headers,
                json={"razorpay_order_id": order_id, "razorpay_payment_id": pay_id, "razorpay_signature": sig},
            )
            assert v1.status_code == 200
            assert v1.json()["status"] == "SUCCESS"
            assert v1.json()["balance_cents"] == 25000
            assert v1.json()["balance_rupees"] == 250.0

            # Duplicate verify callback must return ALREADY_PROCESSED with zero extra credit
            v2 = await client.post(
                "/api/v1/wallets/topup/verify",
                headers=headers,
                json={"razorpay_order_id": order_id, "razorpay_payment_id": pay_id, "razorpay_signature": sig},
            )
            assert v2.status_code == 200
            assert v2.json()["status"] == "ALREADY_PROCESSED"
            assert v2.json()["balance_cents"] == 25000

    wallet = (await db_session.execute(select(Wallet).where(Wallet.user_id == user.id))).scalar_one()
    assert wallet.balance_cents == 25000
    tx_count = await db_session.scalar(select(func.count(WalletTransaction.id)).where(WalletTransaction.wallet_id == wallet.id))
    assert tx_count == 1


@pytest.mark.asyncio
async def test_rejects_wrong_secret_webhook_secret_wrong_order_and_wrong_payment_id(db_session):
    user, headers = await _create_customer_and_headers(db_session)
    order_id = f"order_{uuid.uuid4().hex[:14]}"
    pay_id = f"pay_{uuid.uuid4().hex[:14]}"

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with patch.object(get_payment_provider(), "create_razorpay_order", new=AsyncMock(return_value={"id": order_id, "amount": 25000, "currency": "INR", "status": "created"})):
            create_res = await client.post(
                "/api/v1/wallets/topup/create-order",
                headers=headers,
                json={"amount_cents": 25000, "currency": "INR", "idempotency_key": f"topup_{uuid.uuid4().hex[:12]}"},
            )
        assert create_res.status_code == 200

        # 1. Wrong API Secret
        bad_sig = _sign(order_id, pay_id, WRONG_KEY_SECRET)
        r_wrong_sec = await client.post(
            "/api/v1/wallets/topup/verify",
            headers=headers,
            json={"razorpay_order_id": order_id, "razorpay_payment_id": pay_id, "razorpay_signature": bad_sig},
        )
        assert r_wrong_sec.status_code == 400
        assert "Invalid Razorpay signature" in r_wrong_sec.json()["detail"]

        # 2. Signed with Webhook Secret instead of Key Secret
        wh_sig = _sign(order_id, pay_id, WEBHOOK_SECRET_TEST)
        r_wh_sec = await client.post(
            "/api/v1/wallets/topup/verify",
            headers=headers,
            json={"razorpay_order_id": order_id, "razorpay_payment_id": pay_id, "razorpay_signature": wh_sig},
        )
        assert r_wh_sec.status_code == 400

        # 3. Incorrect Payment ID (signed with genuine key for a different payment_id)
        other_pay_id = f"pay_{uuid.uuid4().hex[:14]}"
        sig_for_pay1 = _sign(order_id, pay_id, KEY_SECRET_TEST)
        r_wrong_pay = await client.post(
            "/api/v1/wallets/topup/verify",
            headers=headers,
            json={"razorpay_order_id": order_id, "razorpay_payment_id": other_pay_id, "razorpay_signature": sig_for_pay1},
        )
        assert r_wrong_pay.status_code == 400

        # 4. Incorrect Order ID (unknown order)
        other_order = f"order_{uuid.uuid4().hex[:14]}"
        sig_unknown_order = _sign(other_order, pay_id, KEY_SECRET_TEST)
        r_wrong_order = await client.post(
            "/api/v1/wallets/topup/verify",
            headers=headers,
            json={"razorpay_order_id": other_order, "razorpay_payment_id": pay_id, "razorpay_signature": sig_unknown_order},
        )
        assert r_wrong_order.status_code == 404

    wallet = (await db_session.execute(select(Wallet).where(Wallet.user_id == user.id))).scalar_one_or_none()
    assert wallet is None or wallet.balance_cents == 0


@pytest.mark.asyncio
async def test_test_live_mismatch_and_stale_credential_refresh(db_session, monkeypatch):
    # Whitespace in env vars is stripped cleanly in Settings & provider refresh
    monkeypatch.setenv("TESTING", "0")
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("RAZORPAY_KEY_ID", "  rzp_live_FreshKey123456  \n")
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", "  live_secret_clean_123456  \n")
    cfg = Settings(_env_file=None)
    assert cfg.RAZORPAY_KEY_ID == LIVE_RAZORPAY_KEY_ID
    assert cfg.RAZORPAY_KEY_SECRET == LIVE_RAZORPAY_KEY_SECRET

    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setattr(settings, "RAZORPAY_KEY_ID", LIVE_RAZORPAY_KEY_ID)
    monkeypatch.setattr(settings, "RAZORPAY_KEY_SECRET", LIVE_RAZORPAY_KEY_SECRET)
    provider = get_payment_provider()
    assert provider.key_mode == "live"
    assert provider.key_secret == LIVE_RAZORPAY_KEY_SECRET

    # Synthetic test order ID must be rejected when live credentials are active
    user, headers = await _create_customer_and_headers(db_session)
    test_sig = _sign("order_test_abc12345", "pay_live_999888777", LIVE_RAZORPAY_KEY_SECRET)
    assert provider.verify_payment_signature("order_test_abc12345", "pay_live_999888777", test_sig) is False

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post(
            "/api/v1/wallets/topup/verify",
            headers=headers,
            json={"razorpay_order_id": "order_test_abc12345", "razorpay_payment_id": "pay_live_999888777", "razorpay_signature": test_sig},
        )
        assert res.status_code == 400
        assert "Test/Live" in res.json()["detail"]

    # Webhook secret accidentally set equal to key secret fails closed
    monkeypatch.setattr(settings, "RAZORPAY_WEBHOOK_SECRET", "live_secret_rotated_987654")
    confused_provider = get_payment_provider()
    live_sig = _sign("order_live_11223344", "pay_live_11223344", LIVE_RAZORPAY_KEY_SECRET)
    assert confused_provider.verify_payment_signature("order_live_11223344", "pay_live_11223344", live_sig) is False


@pytest.mark.asyncio
async def test_captured_250_payment_recovery_credits_wallet_exactly_once(db_session):
    user, headers = await _create_customer_and_headers(db_session)
    order_id = f"order_{uuid.uuid4().hex[:14]}"
    pay_id = f"pay_{uuid.uuid4().hex[:14]}"

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with patch.object(get_payment_provider(), "create_razorpay_order", new=AsyncMock(return_value={"id": order_id, "amount": 25000, "currency": "INR", "status": "created"})):
            create_res = await client.post(
                "/api/v1/wallets/topup/create-order",
                headers=headers,
                json={"amount_cents": 25000, "currency": "INR", "idempotency_key": f"topup_{uuid.uuid4().hex[:12]}"},
            )
        assert create_res.status_code == 200
        internal_payment_id = create_res.json()["payment_id"]

        # Simulate prior verify failure (signature mismatch) while Razorpay actually captured ₹250
        bad_verify = await client.post(
            "/api/v1/wallets/topup/verify",
            headers=headers,
            json={
                "razorpay_order_id": order_id,
                "razorpay_payment_id": pay_id,
                "razorpay_signature": _sign(order_id, pay_id, WRONG_KEY_SECRET),
            },
        )
        assert bad_verify.status_code == 400

        gw_captured = {
            "id": pay_id,
            "order_id": order_id,
            "amount": 25000,
            "currency": "INR",
            "status": "captured",
            "account_id": "acc_TestRzpWallet01",
        }
        # Authoritative recovery reconciles existing Payment record directly from Razorpay
        with patch.object(get_payment_provider(), "fetch_payment", new=AsyncMock(return_value=gw_captured)):
            rec1 = await client.post(
                "/api/v1/wallets/topup/reconcile",
                headers=headers,
                json={"razorpay_order_id": order_id, "razorpay_payment_id": pay_id},
            )
            assert rec1.status_code == 200
            assert rec1.json()["status"] == "SUCCESS"
            assert rec1.json()["balance_cents"] == 25000
            assert rec1.json()["balance_rupees"] == 250.0

            # Idempotent re-recovery never duplicates credit or creates new Payment rows
            rec2 = await client.post(
                "/api/v1/wallets/topup/reconcile",
                headers=headers,
                json={"razorpay_order_id": order_id, "razorpay_payment_id": pay_id},
            )
            assert rec2.status_code == 200
            assert rec2.json()["status"] == "ALREADY_PROCESSED"
            assert rec2.json()["balance_cents"] == 25000

        # Authorized-not-captured payment must NOT fabricate wallet credit
        order_auth = f"order_{uuid.uuid4().hex[:14]}"
        pay_auth = f"pay_{uuid.uuid4().hex[:14]}"
        with patch.object(get_payment_provider(), "create_razorpay_order", new=AsyncMock(return_value={"id": order_auth, "amount": 25000, "currency": "INR", "status": "created"})):
            await client.post(
                "/api/v1/wallets/topup/create-order",
                headers=headers,
                json={"amount_cents": 25000, "currency": "INR", "idempotency_key": f"topup_{uuid.uuid4().hex[:12]}"},
            )
        with patch.object(get_payment_provider(), "fetch_order_payments", new=AsyncMock(return_value={"items": [{"id": pay_auth, "order_id": order_auth, "amount": 25000, "currency": "INR", "status": "authorized", "account_id": "acc_TestRzpWallet01"}]})):
            rec_auth = await client.post(
                "/api/v1/wallets/topup/reconcile",
                headers=headers,
                json={"razorpay_order_id": order_auth},
            )
            assert rec_auth.status_code == 200
            assert rec_auth.json()["status"] == "AUTHORIZED"
            assert rec_auth.json()["balance_cents"] == 25000

    # Verify still only ONE Payment record exists for the recovered ₹250 order and ONE wallet credit tx
    pay_count = await db_session.scalar(select(func.count(Payment.id)).where(Payment.provider_order_id == order_id))
    assert pay_count == 1
    pay_row = await db_session.get(Payment, internal_payment_id)
    assert pay_row.status == "CAPTURED"
    wallet = (await db_session.execute(select(Wallet).where(Wallet.user_id == user.id))).scalar_one()
    assert wallet.balance_cents == 25000
    txs = (await db_session.execute(select(WalletTransaction).where(WalletTransaction.wallet_id == wallet.id))).scalars().all()
    assert len(txs) == 1
    assert txs[0].amount_cents == 25000


@pytest.mark.asyncio
async def test_reconcile_matrix_captured_authorized_failed_unpaid_duplicate_wrong_owner_and_pending_listing(db_session):
    rider_owner, owner_headers = await _create_customer_and_headers(db_session)
    rider_other, other_headers = await _create_customer_and_headers(db_session)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        async def _create_order(oid: str, hdrs):
            with patch.object(
                get_payment_provider(),
                "create_razorpay_order",
                new=AsyncMock(return_value={"id": oid, "amount": 25000, "currency": "INR", "status": "created"}),
            ):
                res = await client.post(
                    "/api/v1/wallets/topup/create-order",
                    headers=hdrs,
                    json={"amount_cents": 25000, "currency": "INR", "idempotency_key": f"topup_{uuid.uuid4().hex[:12]}"},
                )
            assert res.status_code == 200
            return res.json()["payment_id"]

        order_unpaid = f"order_{uuid.uuid4().hex[:14]}"
        order_failed = f"order_{uuid.uuid4().hex[:14]}"
        order_auth = f"order_{uuid.uuid4().hex[:14]}"
        order_captured = f"order_{uuid.uuid4().hex[:14]}"

        await _create_order(order_unpaid, owner_headers)
        await _create_order(order_failed, owner_headers)
        await _create_order(order_auth, owner_headers)
        captured_internal_id = await _create_order(order_captured, owner_headers)

        # Pending endpoint returns only rider_owner's unsettled orders
        pending_res = await client.get("/api/v1/wallets/topup/pending", headers=owner_headers)
        assert pending_res.status_code == 200
        pending_order_ids = {row["order_id"] for row in pending_res.json()}
        assert {order_unpaid, order_failed, order_auth, order_captured}.issubset(pending_order_ids)

        other_pending_res = await client.get("/api/v1/wallets/topup/pending", headers=other_headers)
        assert other_pending_res.status_code == 200
        assert not pending_order_ids.intersection({row["order_id"] for row in other_pending_res.json()})

        # 1. Wrong-owner attempt MUST return 403 Forbidden without invoking gateway or crediting wallet
        with patch.object(get_payment_provider(), "fetch_order_payments", new=AsyncMock()) as mock_gw:
            wrong_owner_res = await client.post(
                "/api/v1/wallets/topup/reconcile",
                headers=other_headers,
                json={"razorpay_order_id": order_captured},
            )
            assert wrong_owner_res.status_code == 403
            mock_gw.assert_not_awaited()

        # 2. Unpaid order (no gateway payment attempt yet) returns UNPAID with zero credit
        with patch.object(
            get_payment_provider(),
            "fetch_order_payments",
            new=AsyncMock(return_value={"entity": "collection", "count": 0, "items": []}),
        ):
            r_unpaid = await client.post(
                "/api/v1/wallets/topup/reconcile",
                headers=owner_headers,
                json={"razorpay_order_id": order_unpaid},
            )
            assert r_unpaid.status_code == 200
            assert r_unpaid.json()["status"] == "UNPAID"
            assert r_unpaid.json()["balance_cents"] == 0

        # 3. Failed gateway payment returns FAILED with zero credit
        with patch.object(
            get_payment_provider(),
            "fetch_order_payments",
            new=AsyncMock(
                return_value={
                    "items": [
                        {
                            "id": f"pay_{uuid.uuid4().hex[:14]}",
                            "order_id": order_failed,
                            "amount": 25000,
                            "currency": "INR",
                            "status": "failed",
                            "error_description": "Payment failed at issuing bank.",
                        }
                    ]
                }
            ),
        ):
            r_failed = await client.post(
                "/api/v1/wallets/topup/reconcile",
                headers=owner_headers,
                json={"razorpay_order_id": order_failed},
            )
            assert r_failed.status_code == 200
            assert r_failed.json()["status"] == "FAILED"
            assert "bank" in r_failed.json()["message"].lower()
            assert r_failed.json()["balance_cents"] == 0

        # 4. Authorized (not captured) returns AUTHORIZED with zero credit
        with patch.object(
            get_payment_provider(),
            "fetch_order_payments",
            new=AsyncMock(
                return_value={
                    "items": [
                        {
                            "id": f"pay_{uuid.uuid4().hex[:14]}",
                            "order_id": order_auth,
                            "amount": 25000,
                            "currency": "INR",
                            "status": "authorized",
                        }
                    ]
                }
            ),
        ):
            r_auth = await client.post(
                "/api/v1/wallets/topup/reconcile",
                headers=owner_headers,
                json={"razorpay_order_id": order_auth},
            )
            assert r_auth.status_code == 200
            assert r_auth.json()["status"] == "AUTHORIZED"
            assert r_auth.json()["balance_cents"] == 0

        # 5. Captured gateway response WITHOUT account_id (matching live Razorpay REST API) credits exact ₹250 once
        cap_pid = f"pay_{uuid.uuid4().hex[:14]}"
        with patch.object(
            get_payment_provider(),
            "fetch_order_payments",
            new=AsyncMock(
                return_value={
                    "items": [
                        {
                            "id": cap_pid,
                            "order_id": order_captured,
                            "amount": 25000,
                            "currency": "INR",
                            "status": "captured",
                        }
                    ]
                }
            ),
        ):
            r_cap = await client.post(
                "/api/v1/wallets/topup/reconcile",
                headers=owner_headers,
                json={"razorpay_order_id": order_captured},
            )
            assert r_cap.status_code == 200
            assert r_cap.json()["status"] == "SUCCESS"
            assert r_cap.json()["balance_cents"] == 25000
            assert r_cap.json()["balance_rupees"] == 250.0

            # 6. Duplicate reconciliation returns ALREADY_PROCESSED with exact same ₹250 balance
            r_dup = await client.post(
                "/api/v1/wallets/topup/reconcile",
                headers=owner_headers,
                json={"razorpay_order_id": order_captured},
            )
            assert r_dup.status_code == 200
            assert r_dup.json()["status"] == "ALREADY_PROCESSED"
            assert r_dup.json()["balance_cents"] == 25000

        # Settled order disappears from unsettled pending list
        pending_after = await client.get("/api/v1/wallets/topup/pending", headers=owner_headers)
        assert pending_after.status_code == 200
        assert order_captured not in {row["order_id"] for row in pending_after.json()}

    wallet = (await db_session.execute(select(Wallet).where(Wallet.user_id == rider_owner.id))).scalar_one()
    assert wallet.balance_cents == 25000
    tx_count = await db_session.scalar(select(func.count(WalletTransaction.id)).where(WalletTransaction.wallet_id == wallet.id))
    assert tx_count == 1
    captured_row = await db_session.get(Payment, captured_internal_id)
    assert captured_row.status == "CAPTURED"
    assert captured_row.provider_payment_id == cap_pid

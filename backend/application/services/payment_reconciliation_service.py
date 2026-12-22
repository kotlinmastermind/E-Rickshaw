"""
Automated Payment & Refund Reconciliation Background Worker.
Periodically queries Razorpay for:
1. Orders created without a saved gateway order_id (crash/timeout recovery via receipt)
2. Pending/authorized payments stuck in CREATED, PENDING, or AUTHORIZED
3. Refunds stuck in INITIATED, PENDING, or GATEWAY_PROCESSING
4. Active wallet RefundLiability platform exposure
"""
import asyncio
import json
import logging
from datetime import datetime, timezone, timedelta
from sqlalchemy import select, text
from backend.infrastructure.database.session import async_session_maker
from backend.infrastructure.database.resilience import create_database_ready_session
from backend.core.worker_logging import worker_logger
from backend.domain.models import (
    Payment,
    PaymentOrderAttempt,
    PaymentReconciliationAnomaly,
    PaymentRefund,
    RefundLiability,
)
from backend.application.services.payment_service import (
    PaymentService,
    transition_payment_status,
    validate_payment_transition,
)
from backend.integrations.payments.provider import get_payment_provider

logger = logging.getLogger("reconciliation.worker")


class PaymentReconciliationService:
    @staticmethod
    async def reconcile_lost_orders():
        """Recovers Payment intents that persisted locally without receiving/saving provider_order_id."""
        provider = get_payment_provider()
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=2)

        async with async_session_maker() as session:
            stmt = select(Payment).where(
                Payment.provider_name == "RAZORPAY",
                Payment.provider_order_id.is_(None),
                Payment.status.in_(["CREATED", "PENDING"]),
                Payment.created_at <= cutoff,
            ).limit(20)
            pending_intents = (await session.execute(stmt)).scalars().all()
            recovered_count = 0

            for pay in pending_intents:
                candidate_receipts = []
                if pay.ride_id:
                    candidate_receipts.append(f"ride_{pay.id.replace('-', '')[:24]}_{pay.amount_cents}"[:40])
                    candidate_receipts.append(f"ride_{pay.ride_id.replace('-', '')[:24]}")
                if pay.idempotency_key and pay.idempotency_key.startswith("wtop_pending_"):
                    candidate_receipts.append(pay.idempotency_key.replace("wtop_pending_", "", 1))
                for rcpt in candidate_receipts:
                    try:
                        orders_resp = await provider.fetch_orders_by_receipt(rcpt)
                        orders = (
                            orders_resp.get("items", [])
                            if isinstance(orders_resp, dict)
                            else (orders_resp or [])
                        )
                        match = next(
                            (
                                o
                                for o in orders
                                if o.get("id")
                                and o.get("amount") == pay.amount_cents
                                and str(o.get("currency") or "INR").upper() == "INR"
                            ),
                            None,
                        )
                        if match:
                            pay.provider_order_id = match["id"]
                            pay.order_creation_lease_owner = None
                            pay.order_creation_lease_expires_at = None
                            session.add(
                                PaymentOrderAttempt(
                                    payment_id=pay.id,
                                    provider_order_id=match["id"],
                                    receipt=rcpt,
                                    amount_cents=pay.amount_cents,
                                    currency="INR",
                                    merchant_account_id=pay.merchant_account_id,
                                    status="RECOVERED",
                                )
                            )
                            await session.commit()
                            recovered_count += 1
                            break
                    except Exception as exc:
                        logger.warning("Lost-order receipt lookup failed for payment %s: %s", pay.id, exc)

            # Also audit stuck CREATING / UNCERTAIN PaymentOrderAttempt rows
            att_stmt = select(PaymentOrderAttempt).where(
                PaymentOrderAttempt.status.in_(["CREATING", "UNCERTAIN"]),
                PaymentOrderAttempt.updated_at <= cutoff,
            ).limit(20)
            stuck_attempts = (await session.execute(att_stmt)).scalars().all()
            for att in stuck_attempts:
                if not att.receipt:
                    continue
                try:
                    orders_resp = await provider.fetch_orders_by_receipt(att.receipt)
                    orders = orders_resp.get("items", []) if isinstance(orders_resp, dict) else (orders_resp or [])
                    match = next(
                        (
                            o
                            for o in orders
                            if o.get("id")
                            and o.get("amount") == att.amount_cents
                            and str(o.get("currency") or "INR").upper() == att.currency.upper()
                            and str(o.get("status") or "").lower() != "attempted_failed"
                        ),
                        None,
                    )
                    if match:
                        pay = (await session.execute(select(Payment).where(Payment.id == att.payment_id).with_for_update())).scalar_one_or_none()
                        att.provider_order_id = match["id"]
                        att.status = "CREATED"
                        att.lease_owner = None
                        att.failure_reason = None
                        if pay and pay.status in ("CREATED", "PENDING") and not pay.provider_order_id:
                            pay.provider_order_id = match["id"]
                            pay.order_creation_lease_owner = None
                            pay.order_creation_lease_expires_at = None
                        await session.commit()
                        recovered_count += 1
                    elif att.created_at <= datetime.now(timezone.utc) - timedelta(minutes=15):
                        att.status = "FAILED"
                        att.lease_owner = None
                        att.failure_reason = att.failure_reason or "Reconciliation timed out: no gateway order created."
                        await session.commit()
                except Exception as exc:
                    logger.warning("Stuck attempt reconciliation failed for %s: %s", att.id, exc)
            return {"recovered_orders": recovered_count}

    @staticmethod
    async def reconcile_pending_payments():
        """Scans pending orders older than 5 minutes and audits them against Razorpay API."""
        provider = get_payment_provider()
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=5)

        async with async_session_maker() as session:
            stmt = select(Payment).where(
                Payment.provider_name == "RAZORPAY",
                Payment.status.in_(["CREATED", "PENDING", "AUTHORIZED"]),
                Payment.created_at <= cutoff,
            ).limit(20)
            pending_payments = (await session.execute(stmt)).scalars().all()

            for pay in pending_payments:
                if not pay.provider_order_id:
                    continue
                try:
                    items_resp = await provider.fetch_order_payments(pay.provider_order_id)
                    items = (
                        items_resp.get("items", [])
                        if isinstance(items_resp, dict)
                        else (items_resp or [])
                    )
                    if not items:
                        continue

                    captured_payment = next(
                        (
                            p
                            for p in items
                            if str(p.get("status") or "").lower() == "captured"
                            and p.get("amount") == pay.amount_cents
                            and str(p.get("currency") or "").upper() == "INR"
                        ),
                        None,
                    )
                    if captured_payment:
                        acct_ok, acct_reason = provider.validate_merchant_account(captured_payment.get("account_id"))
                        if not acct_ok:
                            session.add(
                                PaymentReconciliationAnomaly(
                                    payment_id=pay.id,
                                    provider_name="RAZORPAY",
                                    provider_payment_id=captured_payment.get("id"),
                                    provider_order_id=pay.provider_order_id,
                                    anomaly_type="MERCHANT_ACCOUNT_MISMATCH",
                                    expected_amount_cents=pay.amount_cents,
                                    raw_gateway_amount_cents=captured_payment.get("amount"),
                                    applied_amount_cents=0,
                                    excess_amount_cents=0,
                                    currency="INR",
                                    status="OPEN",
                                    reason=acct_reason[:500],
                                    details_json=json.dumps({"source": "reconcile_pending_payments"}),
                                )
                            )
                            await session.commit()
                            continue

                        logger.info(
                            "Reconciling captured payment %s for order %s",
                            captured_payment["id"],
                            pay.provider_order_id,
                        )
                        service = PaymentService(session)
                        await service.finalize_payment_capture(
                            payment=pay,
                            provider_payment_id=captured_payment["id"],
                        )
                    elif all(str(p.get("status") or "").lower() == "failed" for p in items):
                        if validate_payment_transition(pay.status, "FAILED"):
                            transition_payment_status(pay, "FAILED", context="reconciliation worker")
                            await session.commit()
                except Exception as e:
                    logger.error("Reconciliation error on order %s: %s", pay.provider_order_id, e)

    @staticmethod
    async def reconcile_pending_refunds():
        """Polls Razorpay for refunds stuck in INITIATED/PENDING/GATEWAY_PROCESSING and settles or reverses."""
        provider = get_payment_provider()
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=2)

        async with async_session_maker() as session:
            stmt = select(PaymentRefund).where(
                PaymentRefund.status.in_(["INITIATED", "PENDING", "GATEWAY_PROCESSING"]),
                PaymentRefund.created_at <= cutoff,
            ).limit(20)
            stuck_refunds = (await session.execute(stmt)).scalars().all()
            settled_count = 0
            failed_count = 0

            for refund in stuck_refunds:
                if not refund.provider_refund_id:
                    continue
                try:
                    gw_refund = await provider.fetch_refund(refund.provider_refund_id)
                    if not gw_refund:
                        continue
                    gw_status = str(gw_refund.get("status") or "").lower()
                    gw_amount = int(gw_refund.get("amount") or refund.amount_cents or 0)

                    locked_pay = (
                        await session.execute(select(Payment).where(Payment.id == refund.payment_id).with_for_update())
                    ).scalar_one_or_none()
                    locked_ref = (
                        await session.execute(select(PaymentRefund).where(PaymentRefund.id == refund.id).with_for_update())
                    ).scalar_one_or_none()
                    if not locked_pay or not locked_ref:
                        continue

                    svc = PaymentService(session)
                    if gw_status == "processed":
                        arn = (gw_refund.get("acquirer_data") or {}).get("arn") or refund.provider_refund_id
                        await svc.apply_confirmed_refund_settlement(
                            payment=locked_pay,
                            refund_obj=locked_ref,
                            refund_id=refund.provider_refund_id,
                            raw_refund_amount=gw_amount,
                            reason=locked_ref.reason or "Reconciled settled refund",
                            arn_reference=arn,
                            settled_status="PROCESSED",
                        )
                        await session.commit()
                        settled_count += 1
                    elif gw_status == "failed":
                        await svc.apply_failed_refund_reversal(
                            payment=locked_pay,
                            refund_obj=locked_ref,
                            refund_id=refund.provider_refund_id,
                            raw_refund_amount=gw_amount,
                            failure_reason="Gateway refund failed during reconciliation.",
                        )
                        await session.commit()
                        failed_count += 1
                except Exception as exc:
                    logger.error("Refund reconciliation failed for %s: %s", refund.id, exc)
            return {"settled_refunds": settled_count, "failed_refunds": failed_count}

    @staticmethod
    async def reconcile_refund_liabilities():
        """Scans active refund liabilities and audits total unrecovered platform debt."""
        async with async_session_maker() as session:
            stmt = select(RefundLiability).where(RefundLiability.status == "ACTIVE")
            res = await session.execute(stmt)
            liabs = res.scalars().all()
            total_unrecovered = sum(l.outstanding_recovery_cents for l in liabs)
            if total_unrecovered > 0:
                logger.warning(
                    "Reconciliation: Found %d active refund liabilities totaling INR %.2f.",
                    len(liabs),
                    total_unrecovered / 100.0,
                )
            return {
                "active_count": len(liabs),
                "total_unrecovered_cents": total_unrecovered,
                "total_unrecovered_rupees": round(total_unrecovered / 100.0, 2),
            }


# Stable PostgreSQL advisory-lock key shared by every API instance.
# This prevents each Uvicorn/Gunicorn worker from polling Razorpay independently.
_PAYMENT_RECONCILIATION_LOCK_KEY = 7_318_420_261


async def _run_reconciliation_cycle_with_lock():
    """Run one cycle under a PostgreSQL session-level lock.

    Warm the database connection with a harmless SELECT before acquiring the
    advisory lock. Transient TLS/connection resets are retried only during this
    connection bootstrap; payment/refund reconciliation is never replayed by
    the connection retry helper.
    """
    worker_logger.info("PAYMENT_RECONCILIATION_CYCLE_START")
    lock_session = await create_database_ready_session(
        async_session_maker,
        logger=worker_logger,
        worker_name="payment-reconciliation",
    )
    try:
        bind = lock_session.get_bind()
        if bind.dialect.name != "postgresql":
            # SQLite-backed unit tests/local development do not provide advisory locks.
            await lock_session.close()
            lock_session = None
            await _run_reconciliation_cycle()
            return

        acquired = bool(
            (
                await lock_session.execute(
                    text("SELECT pg_try_advisory_lock(:lock_key)"),
                    {"lock_key": _PAYMENT_RECONCILIATION_LOCK_KEY},
                )
            ).scalar()
        )
        if not acquired:
            worker_logger.info("PAYMENT_RECONCILIATION_CYCLE_SKIPPED reason=advisory_lock_owned_elsewhere")
            return

        try:
            await _run_reconciliation_cycle()
            worker_logger.info("PAYMENT_RECONCILIATION_CYCLE_COMPLETE")
        finally:
            # If the transport drops during unlock, invalidate the session so a
            # session-level advisory lock cannot be returned to the SQLAlchemy pool.
            try:
                await lock_session.execute(
                    text("SELECT pg_advisory_unlock(:lock_key)"),
                    {"lock_key": _PAYMENT_RECONCILIATION_LOCK_KEY},
                )
                await lock_session.commit()
            except Exception as release_error:
                worker_logger.warning(
                    "PAYMENT_RECONCILIATION_LOCK_RELEASE_FAILED invalidating_connection=true exception_type=%s",
                    type(release_error).__name__,
                )
                try:
                    await lock_session.invalidate()
                except Exception:
                    worker_logger.exception("PAYMENT_RECONCILIATION_LOCK_CONNECTION_INVALIDATION_FAILED")
    finally:
        if lock_session is not None:
            await lock_session.close()


async def _run_reconciliation_cycle():
    await PaymentReconciliationService.reconcile_lost_orders()
    await PaymentReconciliationService.reconcile_pending_payments()
    await PaymentReconciliationService.reconcile_pending_refunds()
    await PaymentReconciliationService.reconcile_refund_liabilities()


async def run_payment_reconciliation_loop():
    """Background loop executing payment, order, and refund reconciliation every 300 seconds."""
    worker_logger.info("PAYMENT_RECONCILIATION_WORKER_LOOP_STARTED interval_seconds=300")
    while True:
        try:
            await _run_reconciliation_cycle_with_lock()
        except asyncio.CancelledError:
            break
        except Exception:
            worker_logger.exception("PAYMENT_RECONCILIATION_CYCLE_FAILED")
        await asyncio.sleep(300)
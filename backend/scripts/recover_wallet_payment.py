"""
Idempotent Recovery Script for Razorpay Wallet Top-up Payments.

Usage:
  python -m backend.scripts.recover_wallet_payment [--order-id order_...] [--payment-id <uuid>] [--dry-run]
"""
import argparse
import asyncio
import json
import sys
from typing import Optional

from sqlalchemy import select

from backend.application.services.payment_service import PaymentService
from backend.application.services.wallet_service import WalletService
from backend.domain.models import Payment
from backend.infrastructure.database.session import async_session_maker


async def recover_wallet_payments(
    *,
    order_id: Optional[str] = None,
    internal_payment_id: Optional[str] = None,
    gateway_payment_id: Optional[str] = None,
    amount_cents: int = 25000,
    dry_run: bool = False,
) -> list[dict]:
    results = []
    async with async_session_maker() as db:
        stmt = select(Payment).where(Payment.purpose == "WALLET_TOPUP")
        if internal_payment_id:
            stmt = stmt.where(Payment.id == internal_payment_id.strip())
        elif order_id:
            stmt = stmt.where(Payment.provider_order_id == order_id.strip())
        else:
            stmt = stmt.where(Payment.amount_cents == amount_cents)
        stmt = stmt.order_by(Payment.created_at.desc())

        payments = (await db.execute(stmt)).scalars().all()
        if not payments:
            return [{"status": "NOT_FOUND", "order_id": order_id, "internal_payment_id": internal_payment_id}]

        for pay in payments:
            if dry_run:
                results.append({
                    "internal_payment_id": pay.id,
                    "order_id": pay.provider_order_id,
                    "gateway_payment_id": pay.provider_payment_id,
                    "amount_cents": pay.amount_cents,
                    "currency": pay.currency,
                    "status": pay.status,
                    "dry_run": True,
                })
                continue

            svc = PaymentService(db)
            rec = await svc.reconcile_payment_from_gateway(
                order_id=pay.provider_order_id,
                internal_payment_id=pay.id,
                gateway_payment_id=gateway_payment_id or pay.provider_payment_id,
                expected_purpose="WALLET_TOPUP",
            )
            wallet_bal = await WalletService.get_balance(db, pay.user_id) if pay.user_id else None
            results.append({
                **rec,
                "wallet_balance_cents": wallet_bal.get("balance_cents") if wallet_bal else None,
            })
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Recover captured Razorpay wallet top-up payments idempotently.")
    parser.add_argument("--order-id", default=None, help="Razorpay order_id (e.g. order_U76ScIGBuZoVTV)")
    parser.add_argument("--payment-id", default=None, help="Internal Payment UUID")
    parser.add_argument("--gateway-payment-id", default=None, help="Optional Razorpay pay_... identifier")
    parser.add_argument("--amount-cents", type=int, default=25000, help="Target amount in paise when scanning")
    parser.add_argument("--dry-run", action="store_true", help="Inspect records without calling gateway or writing")
    args = parser.parse_args(argv)

    out = asyncio.run(
        recover_wallet_payments(
            order_id=args.order_id,
            internal_payment_id=args.payment_id,
            gateway_payment_id=args.gateway_payment_id,
            amount_cents=args.amount_cents,
            dry_run=args.dry_run,
        )
    )
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

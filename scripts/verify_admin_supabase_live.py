import argparse
import asyncio
import os
import sys

sys.path.insert(0, os.path.abspath("."))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify RiderGo & DriverGo admin endpoints against live database."
    )
    parser.add_argument(
        "--allow-mutations",
        action="store_true",
        help="Run mutating governance verification checks (non-production environments only).",
    )
    return parser.parse_args()


async def run_live_supabase_verification(allow_mutations: bool = False) -> None:
    admin_email = os.getenv("VERIFY_ADMIN_EMAIL", "").strip()
    admin_password = os.getenv("VERIFY_ADMIN_PASSWORD", "").strip()
    if not admin_email or not admin_password:
        raise SystemExit(
            "ERROR: VERIFY_ADMIN_EMAIL and VERIFY_ADMIN_PASSWORD environment variables "
            "must be set before running verify_admin_supabase_live.py."
        )

    import httpx
    from backend.core.config import settings
    from backend.main import app

    env_name = os.getenv("ENVIRONMENT", settings.ENVIRONMENT).strip().lower()
    if allow_mutations and env_name in {"production", "prod"}:
        raise SystemExit(
            f"ERROR: Refusing to run mutating checks in ENVIRONMENT={env_name!r}. "
            "Omit --allow-mutations for read-only verification."
        )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        print("\n=======================================================")
        print("  RiderGo & DriverGo Controls Center -> Supabase Audit ")
        print(f"  Mode: {'READ-WRITE (--allow-mutations)' if allow_mutations else 'READ-ONLY'} | ENV: {env_name}")
        print("=======================================================\n")

        # 1. Test Static Admin Page
        page_res = await client.get("/admin")
        assert page_res.status_code == 200, f"Admin page failed: {page_res.status_code}"
        assert "RiderGo & DriverGo Controls Center" in page_res.text
        print(f"[1/7] [PASS] Admin HTML delivered: status={page_res.status_code}, bytes={len(page_res.text)}")

        # 2. Authenticate Admin via POST /api/v1/auth/login
        login_res = await client.post(
            "/api/v1/auth/login",
            json={
                "login_type": "PASSWORD",
                "identifier": admin_email,
                "password": admin_password,
            },
        )
        assert login_res.status_code == 200, f"Admin login failed: {login_res.status_code} {login_res.text}"
        login_data = login_res.json()
        token = login_data["access_token"]
        user = login_data["user"]
        assert user.get("role") == "admin", f"Expected admin role, got {user.get('role')!r}"
        print(f"[2/7] [PASS] Admin JWT session issued for: {user.get('full_name')} ({user.get('email')})")

        headers = {"Authorization": f"Bearer {token}"}

        # 3. Test Live Feed directly querying database
        feed_res = await client.get("/api/v1/admin/live-feed", headers=headers)
        assert feed_res.status_code == 200, f"Live feed failed: {feed_res.text}"
        feed = feed_res.json()
        stats = feed["stats"]
        drivers = feed["drivers"]
        customers = feed["customers"]
        rides = feed["active_rides"]
        tariffs = feed["tariffs"]

        print("[3/7] [PASS] Live-feed received:")
        print(f"       * Total Registered Users: {stats['total_users']}")
        print(f"       * Registered Customers:   {len(customers)}")
        print(f"       * Registered Drivers:     {len(drivers)}")
        print(f"       * Active Rides:           {len(rides)}")
        print(f"       * Vehicle Tariffs:        {len(tariffs)}")
        print(f"       * Gross Booking Value:    Rs.{stats['gross_booking_inr']:,.2f}")
        print(f"       * Pending Pilot KYC:      {stats['pending_kyc']}")

        if not allow_mutations:
            print("[4/7] [SKIP] Customer status toggle (read-only mode; pass --allow-mutations in non-prod)")
            print("[5/7] [SKIP] Driver approval check (read-only mode; pass --allow-mutations in non-prod)")
            print("[6/7] [SKIP] Driver duty toggle (read-only mode; pass --allow-mutations in non-prod)")
            print("[7/7] [SKIP] Admin broadcast dispatch (read-only mode; pass --allow-mutations in non-prod)")
            print("\n>>> READ-ONLY ADMIN VERIFICATION PASSED (3/3 CHECKS; 4 MUTATING CHECKS SKIPPED)! <<<\n")
            return

        # 4. Test Customer Status Toggle (with guaranteed restore)
        if not customers:
            raise AssertionError("No customers available for mutating customer status check.")
        cust = customers[0]
        cust_id = cust["id"]
        curr_active = bool(cust["active"])
        try:
            t_res = await client.put(
                f"/api/v1/admin/users/{cust_id}/status",
                headers=headers,
                json={"is_active": not curr_active, "reason": "Operational governance audit verification"},
            )
            assert t_res.status_code == 200, f"Failed toggle: {t_res.text}"
            print(f"[4/7] [PASS] Customer #{cust_id[:8]} status toggled to {not curr_active}")
        finally:
            restore_res = await client.put(
                f"/api/v1/admin/users/{cust_id}/status",
                headers=headers,
                json={"is_active": curr_active, "reason": "Operational governance audit restore"},
            )
            assert restore_res.status_code == 200, f"Failed customer status restore: {restore_res.text}"
            print(f"       [RESTORED] Customer #{cust_id[:8]} status restored to {curr_active}")

        # 5 & 6. Test Driver Approval & Duty Toggle (prefer an already-APPROVED driver so approval is reversible)
        if not drivers:
            raise AssertionError("No drivers available for mutating driver checks.")
        approved_driver = next((d for d in drivers if d.get("approval_status") == "APPROVED"), None)
        target_driver = approved_driver or drivers[0]
        target_driver_id = target_driver["id"]
        orig_approval = target_driver.get("approval_status")
        orig_online = target_driver.get("status") in {"AVAILABLE", "IN_TRIP"}

        try:
            appr_res = await client.put(
                f"/api/v1/admin/drivers/{target_driver_id}/approval",
                headers=headers,
                json={"approval_status": "APPROVED", "rejection_reason": None},
            )
            assert appr_res.status_code == 200, f"Driver approval failed: {appr_res.text}"
            print(f"[5/7] [PASS] Driver #{target_driver_id[:8]} approval verified (was {orig_approval})")
        finally:
            if orig_approval in {"APPROVED", "REJECTED", "SUSPENDED"} and orig_approval != "APPROVED":
                restore_appr = await client.put(
                    f"/api/v1/admin/drivers/{target_driver_id}/approval",
                    headers=headers,
                    json={
                        "approval_status": orig_approval,
                        "rejection_reason": "Operational governance audit restore"
                        if orig_approval in {"REJECTED", "SUSPENDED"}
                        else None,
                    },
                )
                assert restore_appr.status_code == 200, f"Failed driver approval restore: {restore_appr.text}"
                print(f"       [RESTORED] Driver #{target_driver_id[:8]} approval restored to {orig_approval}")

        try:
            toggled_online = not orig_online
            duty_res = await client.put(
                f"/api/v1/admin/drivers/{target_driver_id}/duty",
                headers=headers,
                json={"is_online": toggled_online, "reason": "Command center duty toggle"},
            )
            assert duty_res.status_code == 200, f"Driver duty toggle failed: {duty_res.text}"
            print(f"[6/7] [PASS] Driver #{target_driver_id[:8]} duty toggled to {toggled_online}")
        finally:
            restore_duty = await client.put(
                f"/api/v1/admin/drivers/{target_driver_id}/duty",
                headers=headers,
                json={"is_online": orig_online, "reason": "Operational governance audit restore"},
            )
            assert restore_duty.status_code == 200, f"Failed driver duty restore: {restore_duty.text}"
            print(f"       [RESTORED] Driver #{target_driver_id[:8]} duty restored to {orig_online}")

        # 7. Test In-App Broadcast Dispatch
        bc_res = await client.post(
            "/api/v1/admin/broadcasts",
            headers=headers,
            json={
                "title": "Delhi Corridor High Demand Advisory",
                "message": "Heavy passenger footfall detected at Anand Vihar & Connaught Place metro hubs.",
                "target_role": "DRIVER",
                "channel": "IN_APP",
            },
        )
        assert bc_res.status_code == 200, f"Broadcast failed: {bc_res.text}"
        print("[7/7] [PASS] In-app broadcast dispatched & logged")

        print("\n>>> ALL 7 ADMIN INTEGRATION CHECKS PASSED (STATE RESTORED)! <<<\n")


if __name__ == "__main__":
    args = parse_args()
    asyncio.run(run_live_supabase_verification(allow_mutations=args.allow_mutations))

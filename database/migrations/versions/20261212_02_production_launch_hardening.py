"""Production launch hardening: indexes and immutable-trigger search_path.

Revision ID: 20261212_02
Revises: 20261212_01
"""
from alembic import op

revision = "20261212_02"
down_revision = "20261212_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # This trigger performs no dynamic SQL. Pinning search_path to pg_catalog
    # prevents objects in untrusted schemas from affecting future function edits.
    op.execute("""
        CREATE OR REPLACE FUNCTION public.prevent_ride_commission_snapshot_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            RAISE EXCEPTION 'ride_commission_snapshots is immutable and cannot be updated or deleted';
        END;
        $function$;
    """)

    # Remove only duplicate indexes that are not owned by constraints.
    # Constraint-backed primary/unique indexes are deliberately retained.
    op.execute("DROP INDEX IF EXISTS public.ix_driver_training_modules_module_code")
    op.execute("DROP INDEX IF EXISTS public.ix_payment_webhook_inbox_event_digest")
    op.execute("DROP INDEX IF EXISTS public.ix_ride_commission_snapshots_ride_id")
    op.execute("DROP INDEX IF EXISTS public.ix_support_ticket_escalation_logs_idempotency_key")
    op.execute("DROP INDEX IF EXISTS public.ix_escalation_logs_ticket")

    # Production FK coverage for driver/customer payment lookups.
    op.execute("""
        CREATE INDEX IF NOT EXISTS ix_payments_customer_id
        ON public.payments (customer_id)
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS ix_payments_driver_id
        ON public.payments (driver_id)
    """)

    # The Admin directory filters by zone_type and orders by state/name/id.
    op.execute("""
        CREATE INDEX IF NOT EXISTS ix_geofence_zones_type_state_name_id
        ON public.geofence_zones (zone_type, state_code, name, id)
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS public.ix_geofence_zones_type_state_name_id")
    op.execute("DROP INDEX IF EXISTS public.ix_payments_driver_id")
    op.execute("DROP INDEX IF EXISTS public.ix_payments_customer_id")

    # Recreate the legacy non-constraint indexes only on an explicit rollback.
    op.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ix_driver_training_modules_module_code
        ON public.driver_training_modules (module_code)
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS ix_payment_webhook_inbox_event_digest
        ON public.payment_webhook_inbox (event_digest)
    """)
    op.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ix_ride_commission_snapshots_ride_id
        ON public.ride_commission_snapshots (ride_id)
    """)
    op.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ix_support_ticket_escalation_logs_idempotency_key
        ON public.support_ticket_escalation_logs (idempotency_key)
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS ix_escalation_logs_ticket
        ON public.support_ticket_escalation_logs (ticket_id)
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION public.prevent_ride_commission_snapshot_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $function$
        BEGIN
            RAISE EXCEPTION 'ride_commission_snapshots is immutable and cannot be updated or deleted';
        END;
        $function$;
    """)

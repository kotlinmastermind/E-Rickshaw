"""Production launch hardening: indexes and immutable-trigger search_path.

Revision ID: 20261212_02
Revises: 20261212_01
"""
from alembic import op
import sqlalchemy as sa

revision = "20261212_02"
down_revision = "20261212_01"
branch_labels = None
depends_on = None


def _dialect_schema_prefix() -> str:
    """Return the explicit schema only on PostgreSQL; SQLite has no public schema."""
    return "public." if op.get_bind().dialect.name == "postgresql" else ""


def upgrade() -> None:
    bind = op.get_bind()
    schema = _dialect_schema_prefix()

    # This trigger function is PostgreSQL/PLpgSQL-specific. Keep SQLite
    # migration-chain tests portable while preserving the production hardening.
    if bind.dialect.name == "postgresql":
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
    for index_name in (
        "ix_driver_training_modules_module_code",
        "ix_payment_webhook_inbox_event_digest",
        "ix_ride_commission_snapshots_ride_id",
        "ix_escalation_logs_ticket",
    ):
        op.execute(f"DROP INDEX IF EXISTS {schema}{index_name}")

    # Keep the unique idempotency index when it is the only uniqueness guard.
    # Some older fallback schemas created that index without a table constraint.
    if "support_ticket_escalation_logs" in set(sa.inspect(bind).get_table_names()):
        unique_constraints = sa.inspect(bind).get_unique_constraints(
            "support_ticket_escalation_logs"
        )
        has_idempotency_constraint = any(
            set(constraint.get("column_names") or []) == {"idempotency_key"}
            for constraint in unique_constraints
        )
        if has_idempotency_constraint:
            op.execute(
                f"DROP INDEX IF EXISTS {schema}ix_support_ticket_escalation_logs_idempotency_key"
            )

    # Production FK coverage for driver/customer payment lookups.
    op.execute(f"""
        CREATE INDEX IF NOT EXISTS ix_payments_customer_id
        ON {schema}payments (customer_id)
    """)
    op.execute(f"""
        CREATE INDEX IF NOT EXISTS ix_payments_driver_id
        ON {schema}payments (driver_id)
    """)

    # The Admin directory filters by zone_type and orders by state/name/id.
    op.execute(f"""
        CREATE INDEX IF NOT EXISTS ix_geofence_zones_type_state_name_id
        ON {schema}geofence_zones (zone_type, state_code, name, id)
    """)


def downgrade() -> None:
    bind = op.get_bind()
    schema = _dialect_schema_prefix()

    op.execute(f"DROP INDEX IF EXISTS {schema}ix_geofence_zones_type_state_name_id")
    op.execute(f"DROP INDEX IF EXISTS {schema}ix_payments_driver_id")
    op.execute(f"DROP INDEX IF EXISTS {schema}ix_payments_customer_id")

    # Recreate the legacy non-constraint indexes only on an explicit rollback.
    op.execute(f"""
        CREATE UNIQUE INDEX IF NOT EXISTS ix_driver_training_modules_module_code
        ON {schema}driver_training_modules (module_code)
    """)
    op.execute(f"""
        CREATE INDEX IF NOT EXISTS ix_payment_webhook_inbox_event_digest
        ON {schema}payment_webhook_inbox (event_digest)
    """)
    op.execute(f"""
        CREATE UNIQUE INDEX IF NOT EXISTS ix_ride_commission_snapshots_ride_id
        ON {schema}ride_commission_snapshots (ride_id)
    """)
    op.execute(f"""
        CREATE UNIQUE INDEX IF NOT EXISTS ix_support_ticket_escalation_logs_idempotency_key
        ON {schema}support_ticket_escalation_logs (idempotency_key)
    """)
    op.execute(f"""
        CREATE INDEX IF NOT EXISTS ix_escalation_logs_ticket
        ON {schema}support_ticket_escalation_logs (ticket_id)
    """)

    if bind.dialect.name == "postgresql":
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

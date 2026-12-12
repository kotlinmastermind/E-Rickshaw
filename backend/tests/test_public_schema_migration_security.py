"""Regression tests for the public-schema migration RLS CI guard."""
import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from scripts.check_public_schema_migration_security import (  # noqa: E402
    MIGRATIONS_DIR,
    validate_migration_sources,
)


BASELINE = '''
revision = "20261212_04"
down_revision = "20261212_03"
'''


def test_repository_migrations_preserve_public_schema_rls_policy():
    sources = {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(MIGRATIONS_DIR.glob("*.py"))
    }

    assert sources, f"No Alembic migrations found under {MIGRATIONS_DIR}"
    assert validate_migration_sources(sources) == []


def test_public_table_migration_must_enable_rls():
    sources = {
        "baseline.py": BASELINE,
        "new_table.py": '''
revision = "20261212_05"
down_revision = "20261212_04"
def upgrade():
    op.create_table("ride_receipts")
''',
    }

    errors = validate_migration_sources(sources)

    assert len(errors) == 1
    assert "ride_receipts" in errors[0]
    assert "ENABLE ROW LEVEL SECURITY" in errors[0]


def test_rls_comment_does_not_satisfy_public_table_policy():
    sources = {
        "baseline.py": BASELINE,
        "new_table.py": '''
revision = "20261212_05"
down_revision = "20261212_04"
def upgrade():
    op.create_table("ride_receipts")
    # ALTER TABLE public.ride_receipts ENABLE ROW LEVEL SECURITY
''',
    }

    errors = validate_migration_sources(sources)

    assert len(errors) == 1
    assert "ride_receipts" in errors[0]


def test_public_table_migration_passes_with_explicit_rls():
    sources = {
        "baseline.py": BASELINE,
        "new_table.py": '''
revision = "20261212_05"
down_revision = "20261212_04"
def upgrade():
    op.create_table("ride_receipts")
    op.execute("ALTER TABLE public.ride_receipts ENABLE ROW LEVEL SECURITY")
''',
    }

    assert validate_migration_sources(sources) == []


def test_raw_public_create_table_sql_must_enable_rls():
    sources = {
        "baseline.py": BASELINE,
        "new_table.py": '''
revision = "20261212_05"
down_revision = "20261212_04"
def upgrade():
    op.execute("CREATE TABLE public.ride_receipts (id integer)")
''',
    }

    errors = validate_migration_sources(sources)

    assert len(errors) == 1
    assert "ride_receipts" in errors[0]


def test_raw_public_create_table_passes_with_explicit_rls():
    sources = {
        "baseline.py": BASELINE,
        "new_table.py": '''
revision = "20261212_05"
down_revision = "20261212_04"
def upgrade():
    op.execute("CREATE TABLE public.ride_receipts (id integer)")
    op.execute("ALTER TABLE public.ride_receipts ENABLE ROW LEVEL SECURITY")
''',
    }

    assert validate_migration_sources(sources) == []


def test_dynamic_raw_create_table_sql_fails_closed():
    sources = {
        "baseline.py": BASELINE,
        "new_table.py": '''
revision = "20261212_05"
down_revision = "20261212_04"
def upgrade():
    op.execute(f"CREATE TABLE public.{table_name} (id integer)")
''',
    }

    errors = validate_migration_sources(sources)

    assert any("raw CREATE TABLE SQL is dynamic" in error for error in errors)


def test_non_public_table_does_not_require_public_schema_rls():
    sources = {
        "baseline.py": BASELINE,
        "private_table.py": '''
revision = "20261212_05"
down_revision = "20261212_04"
def upgrade():
    op.create_table("internal_receipts", schema="private")
''',
    }

    assert validate_migration_sources(sources) == []


def test_dynamic_public_table_name_fails_closed():
    sources = {
        "baseline.py": BASELINE,
        "dynamic_table.py": '''
revision = "20261212_05"
down_revision = "20261212_04"
def upgrade():
    op.create_table(table_name)
''',
    }

    errors = validate_migration_sources(sources)

    assert len(errors) == 1
    assert "dynamic op.create_table name" in errors[0]


def test_unrelated_migration_branch_is_not_treated_as_descendant():
    sources = {
        "baseline.py": BASELINE,
        "unrelated.py": '''
revision = "other_branch"
down_revision = "some_other_revision"
def upgrade():
    op.create_table("legacy_private")
''',
    }

    assert validate_migration_sources(sources) == []

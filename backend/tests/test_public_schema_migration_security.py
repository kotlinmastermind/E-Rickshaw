"""Regression tests for the public-schema migration RLS CI guard."""
from scripts.check_public_schema_migration_security import validate_migration_sources


BASELINE = '''
revision = "20261212_04"
down_revision = "20261212_03"
'''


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

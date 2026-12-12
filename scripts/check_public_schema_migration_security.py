#!/usr/bin/env python3
"""Fail CI when a post-default-deny migration creates a public table without RLS.

The production migration enables RLS on every existing public table and removes
client-role default grants for the Alembic owner. PostgreSQL does not provide a
per-role DEFAULT PRIVILEGES switch for automatically enabling RLS on future
tables, so each later migration that creates a public table must enable it
explicitly in the same migration.
"""
from __future__ import annotations

import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

BASELINE_REVISION = "20261212_04"
MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "database" / "migrations" / "versions"

_CREATE_TABLE_RE = re.compile(
    r"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    r"(?:(?P<schema>[A-Za-z_][\w$]*|\"[^\"]+\")\s*\.\s*)?"
    r"(?P<table>[A-Za-z_][\\w$]*|\\"[^\\"]+\\")(?:$|(?=[\\s(;]))",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class MigrationSource:
    path: str
    source: str
    revision: str
    down_revisions: tuple[str, ...]
    tree: ast.Module


def _module_value(tree: ast.Module, name: str) -> ast.AST | None:
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            if any(isinstance(target, ast.Name) and target.id == name for target in statement.targets):
                return statement.value
        elif isinstance(statement, ast.AnnAssign):
            if isinstance(statement.target, ast.Name) and statement.target.id == name:
                return statement.value
    return None


def _literal_revision_list(node: ast.AST | None, *, field: str, path: str) -> tuple[str, ...]:
    if node is None or (isinstance(node, ast.Constant) and node.value is None):
        return ()
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return (node.value,)
    if isinstance(node, (ast.Tuple, ast.List)):
        values: list[str] = []
        for item in node.elts:
            if not isinstance(item, ast.Constant) or not isinstance(item.value, str):
                raise ValueError(f"{path}: {field} must contain literal revision strings")
            values.append(item.value)
        return tuple(values)
    raise ValueError(f"{path}: {field} must be a literal string, tuple, list, or None")


def _read_migration(path: str, source: str) -> MigrationSource | None:
    tree = ast.parse(source, filename=path)
    revision_node = _module_value(tree, "revision")
    if not isinstance(revision_node, ast.Constant) or not isinstance(revision_node.value, str):
        return None
    revision = revision_node.value
    down_revisions = _literal_revision_list(
        _module_value(tree, "down_revision"), field="down_revision", path=path
    )
    return MigrationSource(path, source, revision, down_revisions, tree)


def _is_op_call(call: ast.Call, method: str) -> bool:
    return (
        isinstance(call.func, ast.Attribute)
        and call.func.attr == method
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id in {"op", "batch_op"}
    )


def _static_strings(node: ast.AST) -> Iterable[str]:
    """Yield complete static SQL strings without splitting f-string expressions."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
        return
    if isinstance(node, ast.JoinedStr):
        # Preserve the full SQL statement while marking interpolated values as
        # dynamic. Never yield child constants separately: partial SQL such as
        # "CREATE TABLE public." can otherwise be misread as a literal table.
        yield "".join(
            value.value if isinstance(value, ast.Constant) and isinstance(value.value, str) else "{}"
            for value in node.values
        )
        return
    for child in ast.iter_child_nodes(node):
        yield from _static_strings(child)

def _public_schema(schema_node: ast.AST | None, *, path: str, object_name: str) -> bool:
    if schema_node is None or (isinstance(schema_node, ast.Constant) and schema_node.value is None):
        return True  # Alembic's default schema is public in this application.
    if isinstance(schema_node, ast.Constant) and isinstance(schema_node.value, str):
        return schema_node.value == "public"
    raise ValueError(
        f"{path}: {object_name} uses a dynamic schema; declare it literally so CI can "
        "verify whether public-schema RLS is required"
    )


def _has_explicit_rls(tree: ast.Module, table_name: str) -> bool:
    identifier = rf'(?:"{re.escape(table_name)}"|{re.escape(table_name)})'
    pattern = (
        rf"\bALTER\s+TABLE\s+(?:ONLY\s+)?"
        rf"(?:public\s*\.\s*)?{identifier}\s+"
        rf"ENABLE\s+ROW\s+LEVEL\s+SECURITY\b"
    )
    # Only executable Alembic SQL counts; comments and docstrings must not
    # satisfy the policy check.
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _is_op_call(node, "execute") and node.args:
            for sql in _static_strings(node.args[0]):
                if re.search(pattern, sql, flags=re.IGNORECASE):
                    return True
    return False

def validate_migration_sources(sources: dict[str, str]) -> list[str]:
    """Return policy violations in migrations descended from the default-deny revision."""
    migrations: list[MigrationSource] = []
    errors: list[str] = []
    for path, source in sources.items():
        try:
            migration = _read_migration(path, source)
        except (SyntaxError, ValueError) as exc:
            errors.append(str(exc))
            continue
        if migration is not None:
            migrations.append(migration)

    by_revision: dict[str, MigrationSource] = {}
    for migration in migrations:
        if migration.revision in by_revision:
            errors.append(f"{migration.path}: duplicate revision {migration.revision}")
        by_revision[migration.revision] = migration

    descendants = {BASELINE_REVISION}
    changed = True
    while changed:
        changed = False
        for migration in migrations:
            if migration.revision not in descendants and any(
                parent in descendants for parent in migration.down_revisions
            ):
                descendants.add(migration.revision)
                changed = True

    for migration in migrations:
        if migration.revision == BASELINE_REVISION or migration.revision not in descendants:
            continue

        for node in ast.walk(migration.tree):
            if not isinstance(node, ast.Call):
                continue

            if _is_op_call(node, "create_table"):
                if not node.args or not isinstance(node.args[0], ast.Constant) or not isinstance(node.args[0].value, str):
                    errors.append(
                        f"{migration.path}: dynamic op.create_table name cannot be security-checked; "
                        "use a literal table name"
                    )
                    continue
                table_name = node.args[0].value
                schema_node = next((kw.value for kw in node.keywords if kw.arg == "schema"), None)
                try:
                    is_public = _public_schema(schema_node, path=migration.path, object_name=table_name)
                except ValueError as exc:
                    errors.append(str(exc))
                    continue
                if is_public and not _has_explicit_rls(migration.tree, table_name):
                    errors.append(
                        f"{migration.path}: public table {table_name!r} is created without "
                        "ALTER TABLE ... ENABLE ROW LEVEL SECURITY in the same migration"
                    )

            elif _is_op_call(node, "execute") and node.args:
                sql_fragments = list(_static_strings(node.args[0]))
                for sql in sql_fragments:
                    if not re.search(r"\bCREATE\s+TABLE\b", sql, flags=re.IGNORECASE):
                        continue
                    match = _CREATE_TABLE_RE.search(sql)
                    if not match:
                        errors.append(
                            f"{migration.path}: raw CREATE TABLE SQL is dynamic or cannot be "
                            "classified; use a literal public table name and schema"
                        )
                        continue
                    schema = (match.group("schema") or "").strip('"').lower()
                    if schema not in {"", "public"}:
                        continue
                    table_name = match.group("table").strip('"')
                    if not _has_explicit_rls(migration.tree, table_name):
                        errors.append(
                            f"{migration.path}: raw SQL creates public table {table_name!r} "
                            "without ALTER TABLE ... ENABLE ROW LEVEL SECURITY in the same migration"
                        )

    return errors


def main() -> int:
    if not MIGRATIONS_DIR.is_dir():
        print(f"::error::Migration directory not found: {MIGRATIONS_DIR}")
        return 1

    sources = {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(MIGRATIONS_DIR.glob("*.py"))
    }
    errors = validate_migration_sources(sources)
    if errors:
        for error in errors:
            print(f"::error::{error}")
        return 1

    print(
        "Public-schema migration security check passed: every public table created "
        f"after revision {BASELINE_REVISION} explicitly enables RLS."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

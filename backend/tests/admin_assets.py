"""Helpers for reading the Admin SPA's separated source assets."""
from pathlib import Path

ADMIN_DIR = Path(__file__).resolve().parents[1] / "static" / "admin"


def read_admin_page() -> str:
    return (ADMIN_DIR / "index.html").read_text(encoding="utf-8")


def read_admin_script() -> str:
    return (ADMIN_DIR / "admin.js").read_text(encoding="utf-8")


def read_admin_bundle_source() -> str:
    return read_admin_page() + "\n" + read_admin_script()

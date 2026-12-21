"""Explicit one-shot Production R2 test using the application's Boto3 client.

This is deliberately separate from the QA-only smoke script. It runs only when
called by the guarded Production startup hook, requires Supabase to remain the
active backend, and touches only unique disposable objects in the three private
buckets used by application uploads. It never reads customer records or touches
the public-assets / database-backups buckets.
"""
from __future__ import annotations

import hashlib
import logging
import os
import uuid

from sqlalchemy import text

import httpx

from backend.core.config import settings
from backend.integrations.storage.r2_client import R2ObjectStorage

logger = logging.getLogger("vaisentra.r2_production_smoke")

EXPECTED_PRODUCTION_BUCKETS = (
    "vaisentra-customer-documents",
    "vaisentra-driver-documents",
    "vaisentra-ride-media",
)


def _emit_smoke_event(message: str) -> None:
    """Write a structured smoke marker to stdout and the application logger.

    Render's production log pipeline may suppress INFO logger records during
    startup. Printing the same non-sensitive marker with flush=True makes the
    one-time result observable without exposing credentials, object keys, or
    document data.
    """
    print(message, flush=True)
    logger.info(message)


async def _check_bucket(storage: R2ObjectStorage, bucket: str) -> None:
    key = f"__production_smoke__/boto3-roundtrip-{uuid.uuid4().hex}.txt"
    reference = f"r2://{bucket}/{key}"
    payload = f"VAISENTRA_R2_PRODUCTION_SMOKE:{bucket}:{uuid.uuid4().hex}".encode("ascii")
    digest = hashlib.sha256(payload).hexdigest()
    uploaded = False
    stage = "PUT"

    try:
        await storage.put_bytes(
            bucket=bucket,
            key=key,
            content=payload,
            content_type="text/plain",
            sha256=digest,
        )
        uploaded = True

        stage = "GET"
        actual = await storage.get_bytes(reference)
        if actual != payload:
            raise RuntimeError("Boto3 GET did not return the exact uploaded payload.")

        stage = "PRESIGNED_GET"
        signed_url = await storage.create_signed_get_url(reference, expires_in_seconds=300)
        async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
            response = await client.get(signed_url)
        if response.status_code != 200 or response.content != payload:
            raise RuntimeError("Presigned URL fetch did not return the exact uploaded payload.")

        stage = "DELETE"
        deleted = await storage.delete_object(reference)
        if not deleted:
            raise RuntimeError("Boto3 DELETE did not confirm completion.")

        stage = "VERIFY_DELETE"
        remaining = await storage.get_bytes(reference)
        if remaining is not None:
            raise RuntimeError("Object still exists after the delete operation.")
        uploaded = False

        _emit_smoke_event(
            f"R2_PRODUCTION_SMOKE_PASS bucket={bucket} "
            "operations=PUT,GET,PRESIGNED_GET,DELETE,VERIFY_ABSENT"
        )
    except Exception as exc:
        logger.error(
            "R2_PRODUCTION_SMOKE_FAIL bucket=%s stage=%s exception_type=%s",
            bucket,
            stage,
            type(exc).__name__,
        )
        raise
    finally:
        if uploaded:
            try:
                await storage.delete_object(reference)
                logger.warning("R2_PRODUCTION_SMOKE_CLEANUP bucket=%s attempted=true", bucket)
            except Exception as cleanup_exc:
                logger.error(
                    "R2_PRODUCTION_SMOKE_CLEANUP_FAILED bucket=%s exception_type=%s",
                    bucket,
                    type(cleanup_exc).__name__,
                )


async def run_production_smoke_test(storage: R2ObjectStorage | None = None) -> None:
    """Verify Production S3 credentials without switching the application's backend."""
    if settings.ENVIRONMENT != "production":
        raise RuntimeError("Production R2 smoke test refuses non-production environments.")
    if settings.OBJECT_STORAGE_BACKEND != "supabase":
        raise RuntimeError("Production R2 smoke test requires the Supabase backend to remain active.")
    if settings.R2_PUBLIC_ASSETS_ENABLED:
        raise RuntimeError("Production R2 smoke test refuses while public assets are enabled.")

    configured_buckets = (
        settings.R2_BUCKET_CUSTOMER_DOCUMENTS,
        settings.R2_BUCKET_DRIVER_DOCUMENTS,
        settings.R2_BUCKET_RIDE_MEDIA,
    )
    if configured_buckets != EXPECTED_PRODUCTION_BUCKETS:
        raise RuntimeError("Production R2 smoke test requires the three exact Production private application buckets.")
    if len(set(configured_buckets)) != 3:
        raise RuntimeError("Production R2 smoke test requires three distinct buckets.")

    _emit_smoke_event("R2_PRODUCTION_SMOKE_START buckets=3 backend=supabase")
    client = storage or R2ObjectStorage()
    for bucket in configured_buckets:
        await _check_bucket(client, bucket)

    _emit_smoke_event(
        f"R2_PRODUCTION_SMOKE_COMPLETE buckets={len(configured_buckets)} all_operations=passed"
    )


def summarize_legacy_local_paths(paths: list[str], storage_root: str, *, is_file=None) -> dict[str, int]:
    """Classify absolute local references without exposing their values."""
    file_check = is_file or os.path.isfile
    root = os.path.abspath(storage_root)
    present_under_root = 0
    present_outside_root = 0
    missing_or_unreadable = 0

    for raw_path in paths:
        if not isinstance(raw_path, str) or not os.path.isabs(raw_path):
            missing_or_unreadable += 1
            continue
        path = os.path.abspath(raw_path)
        if not file_check(path) or not os.access(path, os.R_OK):
            missing_or_unreadable += 1
            continue
        try:
            under_root = os.path.commonpath((root, path)) == root
        except ValueError:
            under_root = False
        if under_root:
            present_under_root += 1
        else:
            present_outside_root += 1

    return {
        "total": len(paths),
        "present_under_storage_root": present_under_root,
        "present_outside_storage_root": present_outside_root,
        "missing_or_unreadable": missing_or_unreadable,
    }


async def audit_legacy_local_files() -> dict[str, int]:
    """Read-only existence/permission audit for legacy driver and inspection paths."""
    from backend.infrastructure.database.session import async_session_maker

    query = text(
        """
        SELECT storage_path
          FROM public.driver_documents
         WHERE storage_path IS NOT NULL AND storage_path LIKE '/%'
        UNION ALL
        SELECT storage_path
          FROM public.driver_vehicle_inspection_photos
         WHERE storage_path IS NOT NULL AND storage_path LIKE '/%'
        """
    )
    async with async_session_maker() as session:
        result = await session.execute(query)
        paths = list(result.scalars().all())

    summary = summarize_legacy_local_paths(paths, settings.STORAGE_LOCAL_DIR)
    _emit_smoke_event(
        "LEGACY_LOCAL_FILE_AUDIT "
        f"total={summary['total']} "
        f"present_under_storage_root={summary['present_under_storage_root']} "
        f"present_outside_storage_root={summary['present_outside_storage_root']} "
        f"missing_or_unreadable={summary['missing_or_unreadable']}"
    )
    return summary

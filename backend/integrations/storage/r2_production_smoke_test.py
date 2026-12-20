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
import uuid

import httpx

from backend.core.config import settings
from backend.integrations.storage.r2_client import R2ObjectStorage

logger = logging.getLogger("vaisentra.r2_production_smoke")

EXPECTED_PRODUCTION_BUCKETS = (
    "vaisentra-customer-documents",
    "vaisentra-driver-documents",
    "vaisentra-ride-media",
)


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
        uploaded = False

        stage = "VERIFY_DELETE"
        remaining = await storage.get_bytes(reference)
        if remaining is not None:
            raise RuntimeError("Object still exists after the delete operation.")

        logger.info(
            "R2_PRODUCTION_SMOKE_PASS bucket=%s operations=PUT,GET,PRESIGNED_GET,DELETE,VERIFY_ABSENT",
            bucket,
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

    client = storage or R2ObjectStorage()
    for bucket in configured_buckets:
        await _check_bucket(client, bucket)

    logger.info(
        "R2_PRODUCTION_SMOKE_COMPLETE buckets=%s all_operations=passed",
        len(configured_buckets),
    )

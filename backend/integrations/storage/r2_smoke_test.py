"""One-shot QA-only Cloudflare R2 S3 compatibility smoke test.

Runs as a temporary Render QA start-command step. It deliberately refuses
non-QA bucket names and never lists buckets or touches public/backup buckets.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid

import httpx

from backend.core.config import settings
from backend.integrations.storage.r2_client import R2ObjectStorage

logger = logging.getLogger("vaisentra.r2_qa_smoke")


async def _check_bucket(storage: R2ObjectStorage, bucket: str) -> None:
    key = f"__qa_smoke__/boto3-roundtrip-{uuid.uuid4().hex}.txt"
    reference = f"r2://{bucket}/{key}"
    payload = f"VAISENTRA_R2_QA_SMOKE:{bucket}:{uuid.uuid4().hex}".encode("ascii")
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
        await storage.delete_object(reference)
        uploaded = False

        stage = "VERIFY_DELETE"
        remaining = await storage.get_bytes(reference)
        if remaining is not None:
            raise RuntimeError("Object still exists after the delete operation.")

        logger.info(
            "R2_QA_SMOKE_PASS bucket=%s operations=PUT,GET,PRESIGNED_GET,DELETE,VERIFY_ABSENT",
            bucket,
        )
    except Exception as exc:
        logger.error(
            "R2_QA_SMOKE_FAIL bucket=%s stage=%s exception_type=%s",
            bucket,
            stage,
            type(exc).__name__,
        )
        raise
    finally:
        if uploaded:
            try:
                await storage.delete_object(reference)
                logger.warning("R2_QA_SMOKE_CLEANUP bucket=%s attempted=true", bucket)
            except Exception as cleanup_exc:
                logger.error(
                    "R2_QA_SMOKE_CLEANUP_FAILED bucket=%s exception_type=%s",
                    bucket,
                    type(cleanup_exc).__name__,
                )


async def main() -> None:
    if settings.OBJECT_STORAGE_BACKEND != "r2":
        raise RuntimeError("R2 QA smoke test requires OBJECT_STORAGE_BACKEND=r2.")
    if settings.R2_PUBLIC_ASSETS_ENABLED:
        raise RuntimeError("R2 QA smoke test refuses to run while public assets are enabled.")

    buckets = (
        settings.R2_BUCKET_CUSTOMER_DOCUMENTS,
        settings.R2_BUCKET_DRIVER_DOCUMENTS,
        settings.R2_BUCKET_RIDE_MEDIA,
    )
    if len(set(buckets)) != 3 or any(not bucket.endswith("-qa") for bucket in buckets):
        raise RuntimeError("R2 QA smoke test requires three distinct -qa private bucket names.")

    storage = R2ObjectStorage()
    for bucket in buckets:
        await _check_bucket(storage, bucket)

    logger.info("R2_QA_SMOKE_COMPLETE buckets=%s all_operations=passed", len(buckets))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())

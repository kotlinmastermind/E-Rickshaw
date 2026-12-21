"""Guarded one-shot Production Supabase Storage integration check.

Uses the same SupabaseCloudStorageProvider as application uploads, creates one
synthetic driver document and one synthetic inspection image, verifies private
read + short-lived signed download, then deletes both disposable objects.
No customer/driver rows or existing stored objects are read or modified.
"""
from __future__ import annotations

import hashlib
import io
import logging
import uuid
from typing import Awaitable, Callable
from urllib.parse import quote

from fastapi import UploadFile
from sqlalchemy import text

from backend.core.config import settings
from backend.infrastructure.database.session import async_session_maker
from backend.infrastructure.http.client import get_http_client
from backend.integrations.storage.provider import (
    SupabaseCloudStorageProvider,
    generate_compliance_placeholder_png,
    get_storage_provider,
)

logger = logging.getLogger("vaisentra.supabase_production_smoke")

DRIVER_DOCUMENT_BUCKET = "driver-documents"
INSPECTION_BUCKET = "driver-vehicle-inspections"
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
INSPECTION_MIME_TYPES = {"image/jpeg", "image/png", "image/webp"}
DRIVER_DOCUMENT_MIME_TYPES = {
    "application/pdf", "image/jpeg", "image/png", "image/webp"
}


def _emit_smoke_event(message: str) -> None:
    print(message, flush=True)
    logger.info(message)


async def _assert_private_bucket_configuration() -> None:
    async with async_session_maker() as session:
        result = await session.execute(
            text(
                """
                SELECT id, public, file_size_limit, allowed_mime_types
                  FROM storage.buckets
                 WHERE id IN (:driver_bucket, :inspection_bucket)
                """
            ),
            {
                "driver_bucket": DRIVER_DOCUMENT_BUCKET,
                "inspection_bucket": INSPECTION_BUCKET,
            },
        )
        rows = {row.id: row for row in result}
        policy_result = await session.execute(
            text(
                """
                SELECT policyname, roles::text AS roles,
                       COALESCE(qual, '') AS qual,
                       COALESCE(with_check, '') AS with_check
                  FROM pg_policies
                 WHERE schemaname = 'storage'
                   AND tablename = 'objects'
                """
            )
        )
        policies = list(policy_result)

    expected = {DRIVER_DOCUMENT_BUCKET, INSPECTION_BUCKET}
    if set(rows) != expected:
        raise RuntimeError("Required private Supabase Storage buckets are missing.")
    for bucket in expected:
        row = rows[bucket]
        if row.public:
            raise RuntimeError("A required driver storage bucket is public.")
        if row.file_size_limit is None or int(row.file_size_limit) < MAX_UPLOAD_BYTES:
            raise RuntimeError("A required driver storage bucket has an insufficient file-size limit.")
        allowed = set(row.allowed_mime_types or [])
        required = (
            DRIVER_DOCUMENT_MIME_TYPES
            if bucket == DRIVER_DOCUMENT_BUCKET
            else INSPECTION_MIME_TYPES
        )
        if not required.issubset(allowed):
            raise RuntimeError("A required driver storage bucket has missing MIME type restrictions.")

    for policy in policies:
        expression = f"{policy.qual} {policy.with_check}"
        if any(bucket in expression for bucket in expected):
            roles = str(policy.roles).lower()
            if "public" in roles or "anon" in roles or "authenticated" in roles:
                raise RuntimeError(
                    "Driver private storage has a direct client-access policy; expected backend service-role access only."
                )


async def _delete_object(
    storage: SupabaseCloudStorageProvider,
    storage_path: str,
    expected_bucket: str,
) -> None:
    prefix = f"private://{expected_bucket}/"
    if not storage_path.startswith(prefix):
        raise RuntimeError("Storage provider returned an unexpected private bucket reference.")
    object_key = storage_path[len(prefix):]
    if not object_key:
        raise RuntimeError("Storage provider returned an empty object key.")
    delete_url = (
        f"{storage.supabase_url.rstrip('/')}/storage/v1/object/"
        f"{expected_bucket}/{quote(object_key, safe='/')}"
    )
    response = await get_http_client().delete(
        delete_url,
        headers=storage._auth_headers(),
        timeout=20.0,
    )
    if response.status_code not in {200, 204}:
        raise RuntimeError(f"Supabase Storage cleanup returned HTTP {response.status_code}.")


async def _verify_signed_download(
    signed_url_factory: Callable[[str], Awaitable[str]],
    storage_path: str,
    expected_payload: bytes,
) -> None:
    signed_url = await signed_url_factory(storage_path)
    response = await get_http_client().get(signed_url, timeout=20.0)
    if response.status_code != 200 or response.content != expected_payload:
        raise RuntimeError("Signed private download did not return the exact uploaded test payload.")


async def _check_driver_document(storage: SupabaseCloudStorageProvider) -> None:
    marker = uuid.uuid4().hex
    driver_id = f"smoke-driver-{marker}"
    payload = f"%PDF-1.7 VAISENTRA_SUPABASE_PRODUCTION_SMOKE {marker}".encode("ascii")
    upload = UploadFile(filename="smoke.pdf", file=io.BytesIO(payload))
    storage_path = None
    completed = False
    try:
        storage_path, mime_type, size, digest = await storage.save_driver_document(
            driver_id, "STORAGE_SMOKE", upload
        )
        if not storage_path.startswith(f"private://{DRIVER_DOCUMENT_BUCKET}/"):
            raise RuntimeError("Driver document upload did not return a private Supabase reference.")
        if mime_type != "application/pdf" or size != len(payload) or digest != hashlib.sha256(payload).hexdigest():
            raise RuntimeError("Driver document upload metadata did not match the test payload.")
        downloaded = await storage.get_document_bytes(storage_path)
        if downloaded != payload:
            raise RuntimeError("Private driver document read did not return the uploaded payload.")
        await _verify_signed_download(storage.generate_signed_url, storage_path, payload)
        completed = True
    finally:
        if storage_path and storage_path.startswith(f"private://{DRIVER_DOCUMENT_BUCKET}/"):
            await _delete_object(storage, storage_path, DRIVER_DOCUMENT_BUCKET)
            remaining = await storage.get_document_bytes(storage_path)
            if remaining is not None:
                raise RuntimeError("Driver document test object remains after cleanup.")
    if completed:
        _emit_smoke_event(
            "SUPABASE_STORAGE_SMOKE_PASS bucket=driver-documents "
            "operations=PUT,AUTHENTICATED_GET,SIGNED_GET,DELETE,VERIFY_ABSENT"
        )


async def _check_inspection_photo(storage: SupabaseCloudStorageProvider) -> None:
    marker = uuid.uuid4().hex
    driver_id = f"smoke-driver-{marker}"
    vehicle_id = f"smoke-vehicle-{marker}"
    inspection_id = f"smoke-inspection-{marker}"
    payload = generate_compliance_placeholder_png()
    upload = UploadFile(filename="smoke.png", file=io.BytesIO(payload))
    storage_path = None
    completed = False
    try:
        storage_path, mime_type, size, digest = await storage.save_inspection_photo(
            driver_id,
            vehicle_id,
            inspection_id,
            "FRONT",
            upload,
        )
        if not storage_path.startswith(f"private://{INSPECTION_BUCKET}/"):
            raise RuntimeError("Inspection photo upload did not return a private Supabase reference.")
        if mime_type != "image/png" or size != len(payload) or digest != hashlib.sha256(payload).hexdigest():
            raise RuntimeError("Inspection photo upload metadata did not match the test payload.")
        downloaded = await storage.get_inspection_photo_bytes(storage_path)
        if downloaded != payload:
            raise RuntimeError("Private inspection photo read did not return the uploaded payload.")
        await _verify_signed_download(storage.generate_signed_inspection_url, storage_path, payload)
        completed = True
    finally:
        if storage_path and storage_path.startswith(f"private://{INSPECTION_BUCKET}/"):
            await _delete_object(storage, storage_path, INSPECTION_BUCKET)
            remaining = await storage.get_inspection_photo_bytes(storage_path)
            if remaining is not None:
                raise RuntimeError("Inspection photo test object remains after cleanup.")
    if completed:
        _emit_smoke_event(
            "SUPABASE_STORAGE_SMOKE_PASS bucket=driver-vehicle-inspections "
            "operations=PUT,AUTHENTICATED_GET,SIGNED_GET,DELETE,VERIFY_ABSENT"
        )


async def run_supabase_storage_smoke_test(
    storage: SupabaseCloudStorageProvider | None = None,
) -> None:
    """Run only on an explicit Production startup flag; never change the active backend."""
    if settings.ENVIRONMENT != "production":
        raise RuntimeError("Supabase Storage smoke test refuses non-production environments.")
    if settings.OBJECT_STORAGE_BACKEND != "supabase":
        raise RuntimeError("Supabase Storage smoke test requires OBJECT_STORAGE_BACKEND=supabase.")

    _emit_smoke_event("SUPABASE_STORAGE_SMOKE_START buckets=2 backend=supabase")
    provider = storage or get_storage_provider()
    if not isinstance(provider, SupabaseCloudStorageProvider):
        raise RuntimeError("Supabase Storage smoke test did not resolve the Supabase provider.")
    provider._assert_remote_storage_configuration()
    await _assert_private_bucket_configuration()
    await _check_driver_document(provider)
    await _check_inspection_photo(provider)
    _emit_smoke_event(
        "SUPABASE_STORAGE_SMOKE_COMPLETE buckets=2 all_operations=passed"
    )

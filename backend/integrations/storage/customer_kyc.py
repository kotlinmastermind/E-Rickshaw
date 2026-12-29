"""Fail-closed private storage for customer identity documents.

Customer KYC files never use the local filesystem fallback. Supabase Storage
remains the default backend; Cloudflare R2 can be selected explicitly after its
private bucket credentials and environment-specific bucket configuration exist.
"""
from __future__ import annotations

import hashlib
import re
from urllib.parse import quote, urlsplit

import httpx
from fastapi import HTTPException, status

from backend.core.config import settings
from backend.infrastructure.http.client import get_http_client
from backend.integrations.storage.r2_client import R2ObjectStorage


class CustomerKycStorage:
    def __init__(self, object_storage: R2ObjectStorage | None = None) -> None:
        self.base_url = (settings.SUPABASE_URL or "").rstrip("/")
        self.service_role_key = getattr(settings, "SUPABASE_SERVICE_ROLE_KEY", "") or ""
        self.bucket = getattr(settings, "CUSTOMER_KYC_STORAGE_BUCKET", "customer-kyc-documents")
        self.object_storage = object_storage or R2ObjectStorage()

    @property
    def _uses_r2(self) -> bool:
        return (getattr(settings, "OBJECT_STORAGE_BACKEND", "supabase") or "supabase").lower() == "r2"

    def _assert_r2_customer_bucket(self) -> str:
        bucket = settings.R2_BUCKET_CUSTOMER_DOCUMENTS
        if not bucket or bucket == settings.R2_BUCKET_PUBLIC_ASSETS:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Customer identity documents require a dedicated private object-storage bucket.",
            )
        return bucket

    def _headers(self, content_type: str = "application/json") -> dict[str, str]:
        if not self.base_url or not self.service_role_key:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Customer KYC private storage is not configured.",
            )
        # Supabase sb_secret_* keys are API keys, not JWTs. Send the credential
        # through apikey only; using it as a Bearer JWT causes Invalid JWT errors.
        return {
            "apikey": self.service_role_key,
            "Content-Type": content_type,
        }

    async def _assert_private_bucket(self, client: httpx.AsyncClient, timeout: float = 12.0) -> None:
        headers = self._headers()
        url = f"{self.base_url}/storage/v1/bucket/{quote(self.bucket, safe='')}"
        try:
            response = await client.get(url, headers=headers, timeout=timeout)
        except httpx.RequestError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Customer KYC private storage is temporarily unavailable.") from exc
        if response.status_code != 200:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Customer KYC private storage bucket is missing or inaccessible.")
        try:
            bucket_config = response.json()
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Customer KYC storage configuration could not be verified.") from exc
        if not isinstance(bucket_config, dict) or bucket_config.get("public") is not False:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Customer KYC storage bucket must be private.")

    async def upload(self, *, user_id: str, document_id: str, extension: str, mime_type: str, content: bytes) -> str:
        if (
            not re.fullmatch(r"[a-zA-Z0-9_-]+", user_id or "")
            or not re.fullmatch(r"[a-zA-Z0-9_-]+", document_id or "")
            or extension.lower() not in {"pdf", "jpg", "jpeg", "png"}
            or not content
        ):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid customer KYC upload reference.")
        if self._uses_r2:
            bucket = self._assert_r2_customer_bucket()
            object_path = f"customers/{user_id}/kyc/{document_id}.{extension}"
            await self.object_storage.put_bytes(
                bucket=bucket,
                key=object_path,
                content=content,
                content_type=mime_type,
                sha256=hashlib.sha256(content).hexdigest(),
            )
            return f"r2://{bucket}/{object_path}"

        object_path = f"{user_id}/{document_id}.{extension}"
        encoded_path = quote(object_path, safe="/")
        url = f"{self.base_url}/storage/v1/object/{quote(self.bucket, safe='')}/{encoded_path}"
        headers = self._headers(mime_type)
        headers["x-upsert"] = "false"
        try:
            client = get_http_client()
            await self._assert_private_bucket(client, timeout=20.0)
            response = await client.post(url, content=content, headers=headers, timeout=20.0)
        except HTTPException:
            raise
        except httpx.RequestError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Customer KYC document could not be uploaded to private storage.") from exc
        if response.status_code not in (200, 201):
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Customer KYC document could not be saved to private storage.")
        return f"private://{self.bucket}/{object_path}"

    def _normalize_supabase_signed_url(self, signed_url: str) -> str:
        """Accept only same-origin HTTPS signed URLs or relative Supabase Storage paths."""
        try:
            if "\\" in signed_url or any(ord(char) < 32 for char in signed_url):
                raise ValueError("signed URL contains invalid characters")
            parsed = urlsplit(signed_url)
            if parsed.scheme or parsed.netloc:
                base = urlsplit(self.base_url)
                signed_port = parsed.port
                base_port = base.port
                effective_signed_port = signed_port or (443 if parsed.scheme.lower() == "https" else None)
                effective_base_port = base_port or (443 if base.scheme.lower() == "https" else None)
                if (
                    parsed.scheme.lower() != "https"
                    or parsed.hostname is None
                    or base.hostname is None
                    or parsed.hostname.lower() != base.hostname.lower()
                    or effective_signed_port != effective_base_port
                    or parsed.username is not None
                    or parsed.password is not None
                    or not parsed.path.startswith("/storage/v1/")
                    or parsed.fragment
                ):
                    raise ValueError("signed URL origin is not trusted")
                return signed_url

            if parsed.path.startswith("//"):
                raise ValueError("signed URL path is invalid")
            if signed_url.startswith("/storage/v1/"):
                return f"{self.base_url}{signed_url}"
            if not parsed.path:
                raise ValueError("signed URL path is empty")
            return f"{self.base_url}/storage/v1/{signed_url.lstrip('/')}"
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Customer KYC signed URL origin could not be verified.",
            ) from exc

    async def create_signed_url(self, storage_path: str, expires_in_seconds: int = 60) -> str:
        if self._uses_r2 and storage_path.startswith("r2://"):
            bucket = self._assert_r2_customer_bucket()
            actual_bucket, _ = self.object_storage.parse_private_reference(storage_path)
            if actual_bucket != bucket:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid customer KYC storage reference.")
            return await self.object_storage.create_signed_get_url(storage_path, expires_in_seconds)

        # Continue to support historical Supabase private:// references after
        # switching new uploads to R2; existing KYC records are not auto-migrated.
        prefix = f"private://{self.bucket}/"
        if not storage_path.startswith(prefix):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid customer KYC storage reference.")
        object_path = storage_path[len(prefix):]
        encoded_path = quote(object_path, safe="/")
        url = f"{self.base_url}/storage/v1/object/sign/{quote(self.bucket, safe='')}/{encoded_path}"
        headers = self._headers()
        try:
            client = get_http_client()
            await self._assert_private_bucket(client, timeout=12.0)
            response = await client.post(url, json={"expiresIn": expires_in_seconds}, headers=headers, timeout=12.0)
        except HTTPException:
            raise
        except httpx.RequestError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Customer KYC document access is temporarily unavailable.") from exc
        if response.status_code != 200:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Customer KYC document access could not be authorized.")
        try:
            signed_url = response.json().get("signedURL")
        except (ValueError, AttributeError) as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Customer KYC signed URL response was invalid.") from exc
        if not isinstance(signed_url, str) or not signed_url:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Customer KYC signed URL was not returned by storage.")
        return self._normalize_supabase_signed_url(signed_url)

    async def delete(self, storage_path: str) -> None:
        if self._uses_r2 and storage_path.startswith("r2://"):
            bucket = self._assert_r2_customer_bucket()
            actual_bucket, _ = self.object_storage.parse_private_reference(storage_path)
            if actual_bucket != bucket:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid customer KYC storage reference.")
            await self.object_storage.delete_object(storage_path)
            return

        # Historical customer KYC references stay on the existing Supabase bucket.
        prefix = f"private://{self.bucket}/"
        if not storage_path.startswith(prefix):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid customer KYC storage reference.")
        object_path = storage_path[len(prefix):]
        encoded_path = quote(object_path, safe="/")
        url = f"{self.base_url}/storage/v1/object/{quote(self.bucket, safe='')}/{encoded_path}"
        headers = self._headers()
        try:
            client = get_http_client()
            await self._assert_private_bucket(client, timeout=12.0)
            response = await client.delete(url, headers=headers, timeout=12.0)
        except HTTPException:
            raise
        except httpx.RequestError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Customer KYC document could not be removed from private storage.") from exc
        if response.status_code not in (200, 204, 404):
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Customer KYC document could not be removed from private storage.")


customer_kyc_storage = CustomerKycStorage()

"""Private Cloudflare R2 object-storage client using the S3-compatible API.

Objects in this module are private by default. Public delivery is intentionally
separated from private KYC, driver, ride-media, and backup buckets.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any, Optional

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import HTTPException, status

from backend.core.config import settings


class R2ObjectStorage:
    """Small async facade over boto3 for private Cloudflare R2 objects."""

    def __init__(self, client: Any = None) -> None:
        self._client_override = client
        self._client_instance: Any = None

    @property
    def private_buckets(self) -> set[str]:
        return {
            settings.R2_BUCKET_CUSTOMER_DOCUMENTS,
            settings.R2_BUCKET_DRIVER_DOCUMENTS,
            settings.R2_BUCKET_RIDE_MEDIA,
            settings.R2_BUCKET_DATABASE_BACKUPS,
        }

    def _require_configuration(self) -> None:
        account_id = (settings.R2_ACCOUNT_ID or "").strip()
        access_key = (settings.R2_ACCESS_KEY_ID or "").strip()
        secret_key = (settings.R2_SECRET_ACCESS_KEY or "").strip()
        if (
            not re.fullmatch(r"[a-fA-F0-9]{32}", account_id)
            or not access_key
            or not secret_key
        ):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Private object storage is not configured.",
            )

    def _client(self) -> Any:
        if self._client_override is not None:
            return self._client_override
        if self._client_instance is None:
            self._require_configuration()
            endpoint = f"https://{settings.R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
            self._client_instance = boto3.client(
                "s3",
                endpoint_url=endpoint,
                aws_access_key_id=settings.R2_ACCESS_KEY_ID,
                aws_secret_access_key=settings.R2_SECRET_ACCESS_KEY,
                region_name="auto",
                config=Config(
                    signature_version="s3v4",
                    s3={"addressing_style": "path"},
                    retries={"max_attempts": 2, "mode": "standard"},
                    connect_timeout=5,
                    read_timeout=20,
                ),
            )
        return self._client_instance

    def parse_private_reference(self, storage_path: str) -> tuple[str, str]:
        if not isinstance(storage_path, str) or not storage_path.startswith("r2://"):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid private object reference.")
        bucket_and_key = storage_path[len("r2://"):]
        bucket, separator, key = bucket_and_key.partition("/")
        segments = key.split("/") if separator else []
        if (
            bucket not in self.private_buckets
            or not key
            or key.startswith("/")
            or any(segment in {"", ".", ".."} for segment in segments)
        ):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid private object reference.")
        return bucket, key

    @staticmethod
    def _storage_unavailable(exc: Exception) -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Private object storage is temporarily unavailable.",
        )

    async def put_bytes(
        self,
        *,
        bucket: str,
        key: str,
        content: bytes,
        content_type: str,
        sha256: Optional[str] = None,
    ) -> None:
        if bucket not in self.private_buckets or not key or not content:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid private object upload.")
        self._require_configuration_if_not_injected()

        def _put() -> None:
            extra: dict[str, Any] = {
                "Bucket": bucket,
                "Key": key,
                "Body": content,
                "ContentType": content_type,
                "CacheControl": "private, no-store",
            }
            if sha256:
                extra["Metadata"] = {"sha256": sha256}
            self._client().put_object(**extra)

        try:
            await asyncio.to_thread(_put)
        except HTTPException:
            raise
        except (BotoCoreError, ClientError, OSError) as exc:
            raise self._storage_unavailable(exc) from exc

    async def put_public_bytes(
        self,
        *,
        bucket: str,
        key: str,
        content: bytes,
        content_type: str,
        sha256: Optional[str] = None,
    ) -> None:
        """Upload an intentionally public asset to the dedicated public bucket."""
        if bucket != settings.R2_BUCKET_PUBLIC_ASSETS or not key or not content:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid public asset upload.")
        self._require_configuration_if_not_injected()

        def _put() -> None:
            extra: dict[str, Any] = {
                "Bucket": bucket,
                "Key": key,
                "Body": content,
                "ContentType": content_type,
                "CacheControl": "public, max-age=31536000, immutable",
            }
            if sha256:
                extra["Metadata"] = {"sha256": sha256}
            self._client().put_object(**extra)

        try:
            await asyncio.to_thread(_put)
        except HTTPException:
            raise
        except (BotoCoreError, ClientError, OSError) as exc:
            raise self._storage_unavailable(exc) from exc

    async def get_bytes(self, storage_path: str) -> Optional[bytes]:
        bucket, key = self.parse_private_reference(storage_path)
        self._require_configuration_if_not_injected()

        def _get() -> Optional[bytes]:
            try:
                response = self._client().get_object(Bucket=bucket, Key=key)
                body = response["Body"]
                try:
                    return body.read()
                finally:
                    close = getattr(body, "close", None)
                    if callable(close):
                        close()
            except ClientError as exc:
                code = str(exc.response.get("Error", {}).get("Code", ""))
                if code in {"NoSuchKey", "NoSuchObject", "404", "NotFound"}:
                    return None
                raise

        try:
            return await asyncio.to_thread(_get)
        except HTTPException:
            raise
        except (BotoCoreError, ClientError, OSError, KeyError) as exc:
            raise self._storage_unavailable(exc) from exc

    async def create_signed_get_url(self, storage_path: str, expires_in_seconds: int = 300) -> str:
        bucket, key = self.parse_private_reference(storage_path)
        self._require_configuration_if_not_injected()
        expiry = max(1, min(int(expires_in_seconds), 3600))

        def _presign() -> str:
            return self._client().generate_presigned_url(
                "get_object",
                Params={"Bucket": bucket, "Key": key},
                ExpiresIn=expiry,
            )

        try:
            return await asyncio.to_thread(_presign)
        except HTTPException:
            raise
        except (BotoCoreError, ClientError, OSError) as exc:
            raise self._storage_unavailable(exc) from exc

    async def delete_object(self, storage_path: str) -> bool:
        bucket, key = self.parse_private_reference(storage_path)
        self._require_configuration_if_not_injected()

        def _delete() -> None:
            self._client().delete_object(Bucket=bucket, Key=key)

        try:
            await asyncio.to_thread(_delete)
            return True
        except HTTPException:
            raise
        except (BotoCoreError, ClientError, OSError) as exc:
            raise self._storage_unavailable(exc) from exc

    def _require_configuration_if_not_injected(self) -> None:
        if self._client_override is None:
            self._require_configuration()

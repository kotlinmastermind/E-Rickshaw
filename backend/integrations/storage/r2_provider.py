"""Cloudflare R2 implementation of the application's private storage contract.

New uploads use R2. Existing Supabase private:// and local paths remain readable
through the legacy provider until their records/files are migrated and verified.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
from typing import Optional, Tuple

from fastapi import HTTPException, UploadFile, status

from backend.core.config import settings
from backend.integrations.storage.provider import (
    LocalPrivateStorageProvider,
    StorageProvider,
    SupabaseCloudStorageProvider,
)
from backend.integrations.storage.r2_client import R2ObjectStorage


class R2StorageProvider(StorageProvider):
    def __init__(
        self,
        validator: LocalPrivateStorageProvider,
        *,
        object_storage: Optional[R2ObjectStorage] = None,
        legacy_provider: Optional[SupabaseCloudStorageProvider] = None,
    ) -> None:
        self.validator = validator
        self.object_storage = object_storage or R2ObjectStorage()
        self.legacy_provider = legacy_provider or SupabaseCloudStorageProvider(validator)

    async def _stage_and_upload(
        self,
        *,
        staged_path: str,
        bucket: str,
        object_key: str,
        mime_type: str,
        sha256: str,
    ) -> str:
        try:
            content = await asyncio.to_thread(self._read_staged_file, staged_path)
            await self.object_storage.put_bytes(
                bucket=bucket,
                key=object_key,
                content=content,
                content_type=mime_type,
                sha256=sha256,
            )
            return f"r2://{bucket}/{object_key}"
        finally:
            # The local provider is used only for the established file validation
            # and hashing rules. It is never a storage fallback in R2 mode.
            try:
                await asyncio.to_thread(os.remove, staged_path)
            except FileNotFoundError:
                pass

    @staticmethod
    def _read_staged_file(path: str) -> bytes:
        with open(path, "rb") as stream:
            return stream.read()

    async def save_driver_document(self, driver_id: str, document_type: str, file: UploadFile) -> Tuple[str, str, int, str]:
        staged_path, mime_type, size, digest = await self.validator.save_driver_document(driver_id, document_type, file)
        extension = {
            "application/pdf": "pdf",
            "image/jpeg": "jpg",
            "image/png": "png",
            "image/webp": "webp",
        }[mime_type]
        object_key = f"drivers/{driver_id}/documents/{document_type.lower()}_{digest[:12]}.{extension}"
        reference = await self._stage_and_upload(
            staged_path=staged_path,
            bucket=settings.R2_BUCKET_DRIVER_DOCUMENTS,
            object_key=object_key,
            mime_type=mime_type,
            sha256=digest,
        )
        return reference, mime_type, size, digest

    async def generate_signed_url(self, storage_path: str, expires_in_seconds: int = 300) -> str:
        if storage_path.startswith("r2://"):
            return await self.object_storage.create_signed_get_url(storage_path, expires_in_seconds)
        return await self.legacy_provider.generate_signed_url(storage_path, expires_in_seconds)

    async def get_document_bytes(self, storage_path: str) -> Optional[bytes]:
        if storage_path.startswith("r2://"):
            return await self.object_storage.get_bytes(storage_path)
        return await self.legacy_provider.get_document_bytes(storage_path)

    async def save_inspection_photo(self, driver_id: str, vehicle_id: str, inspection_id: str, photo_category: str, file: UploadFile) -> Tuple[str, str, int, str]:
        staged_path, mime_type, size, digest = await self.validator.save_inspection_photo(
            driver_id, vehicle_id, inspection_id, photo_category, file
        )
        extension = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}[mime_type]
        category = photo_category.strip().lower()
        object_key = (
            f"driver-vehicle-inspections/{driver_id}/{vehicle_id}/{inspection_id}/"
            f"{category}_{digest[:12]}.{extension}"
        )
        reference = await self._stage_and_upload(
            staged_path=staged_path,
            bucket=settings.R2_BUCKET_RIDE_MEDIA,
            object_key=object_key,
            mime_type=mime_type,
            sha256=digest,
        )
        return reference, mime_type, size, digest

    async def generate_signed_inspection_url(self, storage_path: str, expires_in_seconds: int = 900) -> str:
        if storage_path.startswith("r2://"):
            return await self.object_storage.create_signed_get_url(storage_path, expires_in_seconds)
        return await self.legacy_provider.generate_signed_inspection_url(storage_path, expires_in_seconds)

    async def get_inspection_photo_bytes(self, storage_path: str) -> Optional[bytes]:
        if storage_path.startswith("r2://"):
            return await self.object_storage.get_bytes(storage_path)
        return await self.legacy_provider.get_inspection_photo_bytes(storage_path)

    async def save_audio_segment(self, ride_id: str, session_id: str, segment_sequence: int, encrypted_bytes: bytes) -> Tuple[str, int, str]:
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", ride_id) or not re.fullmatch(r"[a-zA-Z0-9_-]+", session_id):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid audio recording identifier.")
        size = len(encrypted_bytes)
        if size == 0:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Encrypted audio segment cannot be empty.")
        if size > settings.STORAGE_MAX_FILE_SIZE_BYTES:
            raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Audio segment exceeds size limit.")

        digest = hashlib.sha256(encrypted_bytes).hexdigest()
        object_key = f"audio-recordings/{ride_id}/{session_id}/segment_{segment_sequence:04d}.enc"
        await self.object_storage.put_bytes(
            bucket=settings.R2_BUCKET_RIDE_MEDIA,
            key=object_key,
            content=encrypted_bytes,
            content_type="application/octet-stream",
            sha256=digest,
        )
        return f"r2://{settings.R2_BUCKET_RIDE_MEDIA}/{object_key}", size, digest

    async def generate_signed_audio_url(self, storage_path: str, expires_in_seconds: int = 300) -> str:
        if storage_path.startswith("r2://"):
            return await self.object_storage.create_signed_get_url(storage_path, expires_in_seconds)
        return await self.legacy_provider.generate_signed_audio_url(storage_path, expires_in_seconds)

    async def get_audio_segment_bytes(self, storage_path: str) -> Optional[bytes]:
        if storage_path.startswith("r2://"):
            return await self.object_storage.get_bytes(storage_path)
        return await self.legacy_provider.get_audio_segment_bytes(storage_path)

    async def purge_audio_segment(self, storage_path: str) -> bool:
        if storage_path.startswith("r2://"):
            return await self.object_storage.delete_object(storage_path)
        return await self.legacy_provider.purge_audio_segment(storage_path)

import asyncio
import os
import hashlib
import hmac
import time
import re
import zlib
import struct
import urllib.parse
from abc import ABC, abstractmethod
from typing import Dict, Tuple, Optional
from fastapi import UploadFile, HTTPException, status
from backend.core.config import settings
from backend.infrastructure.http.client import get_http_client

ALLOWED_MIME_TYPES = {
    "application/pdf": [b"%PDF"],
    "image/jpeg": [b"\xff\xd8\xff"],
    "image/png": [b"\x89PNG\r\n\x1a\n"],
    "image/webp": [b"RIFF"]
}

PERMITTED_EXTENSIONS = {"pdf", "jpg", "jpeg", "png", "webp"}

MIME_EXTENSION_MAP = {
    "application/pdf": {"pdf"},
    "image/jpeg": {"jpg", "jpeg"},
    "image/png": {"png"},
    "image/webp": {"webp"}
}

def generate_compliance_placeholder_png(doc_type: str = "DOCUMENT", filename: str = "document.png", status: str = "VERIFIED") -> bytes:
    """Generates a valid standalone PNG with a high-tech dark cockpit background and document badge."""
    width, height = 500, 320
    bg_color = bytes([16, 24, 38])
    card_color = bytes([24, 34, 52])
    accent_green = bytes([0, 230, 153])
    
    rows = []
    for y in range(height):
        row = bytearray(b'\x00')
        for x in range(width):
            if y < 8 or ((20 <= x <= width - 20 and 20 <= y <= height - 20) and (x in (20, width - 20) or y in (20, height - 20))):
                row.extend(accent_green)
            elif 20 <= x <= width - 20 and 20 <= y <= height - 20:
                row.extend(card_color)
            else:
                row.extend(bg_color)
        rows.append(bytes(row))
        
    raw_data = b''.join(rows)
    compressed = zlib.compress(raw_data, level=6)
    
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
        
    png = b'\x89PNG\r\n\x1a\n'
    png += chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
    png += chunk(b'IDAT', compressed)
    png += chunk(b'IEND', b'')
    return png

class StorageProvider(ABC):
    @abstractmethod
    async def save_driver_document(self, driver_id: str, document_type: str, file: UploadFile) -> Tuple[str, str, int, str]:
        """Returns (storage_path, mime_type, file_size_bytes, file_hash_sha256)."""
        pass

    @abstractmethod
    async def generate_signed_url(self, storage_path: str, expires_in_seconds: int = 300) -> str:
        """Returns a short-lived authorized download URL for private KYC documents."""
        pass

    @abstractmethod
    async def get_document_bytes(self, storage_path: str) -> Optional[bytes]:
        """Returns binary bytes of document file if found, else None."""
        pass

    @abstractmethod
    async def save_inspection_photo(self, driver_id: str, vehicle_id: str, inspection_id: str, photo_category: str, file: UploadFile) -> Tuple[str, str, int, str]:
        """Saves an inspection photograph into the private bucket. Returns (storage_path, mime_type, file_size_bytes, file_hash_sha256)."""
        pass

    @abstractmethod
    async def generate_signed_inspection_url(self, storage_path: str, expires_in_seconds: int = 900) -> str:
        """Returns a short-lived authorized download URL for private inspection photographs."""
        pass

    @abstractmethod
    async def get_inspection_photo_bytes(self, storage_path: str) -> Optional[bytes]:
        """Returns binary bytes of inspection photo if found, else None."""
        pass

    @abstractmethod
    async def save_audio_segment(self, ride_id: str, session_id: str, segment_sequence: int, encrypted_bytes: bytes) -> Tuple[str, int, str]:
        """Saves an encrypted in-cabin audio segment to private storage. Returns (storage_path, file_size_bytes, sha256_hash)."""
        pass

    @abstractmethod
    async def generate_signed_audio_url(self, storage_path: str, expires_in_seconds: int = 300) -> str:
        """Returns a short-lived authorized download URL for private audio segment."""
        pass

    @abstractmethod
    async def get_audio_segment_bytes(self, storage_path: str) -> Optional[bytes]:
        """Returns binary bytes of encrypted audio segment if found, else None."""
        pass

    @abstractmethod
    async def purge_audio_segment(self, storage_path: str) -> bool:
        """Permanently purges expired or withdrawn audio segment from storage."""
        pass


def verify_signed_url_token(rel_path: str, expires: int, signature: str) -> bool:
    """Verifies that the HMAC signature and timestamp for a local private storage file are valid."""
    if expires < int(time.time()):
        return False
    sig_payload = f"{rel_path}:{expires}".encode("utf-8")
    expected = hmac.new(settings.SECRET_KEY.encode("utf-8"), sig_payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.lower(), signature.lower())


class LocalPrivateStorageProvider(StorageProvider):
    def __init__(self, base_dir: str):
        self.base_dir = os.path.abspath(base_dir)
        os.makedirs(self.base_dir, exist_ok=True)

    async def save_driver_document(self, driver_id: str, document_type: str, file: UploadFile) -> Tuple[str, str, int, str]:
        # Task 045: Prevent arbitrary file uploads & directory traversal
        if not re.match(r"^[a-zA-Z0-9_-]+$", driver_id):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid driver identifier format.")
        if not re.match(r"^[a-zA-Z0-9_-]+$", document_type):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid document type format.")

        filename = file.filename or ""
        ext = os.path.splitext(filename)[1].lower().lstrip(".")
        if ext and ext not in PERMITTED_EXTENSIONS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Security validation failed: File extension .{ext} is not permitted. Permitted: {', '.join(sorted(PERMITTED_EXTENSIONS))}."
            )

        # Read initial bytes to verify magic number
        header = await file.read(16)
        if not header:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")

        # Validate MIME & magic bytes (Task 044)
        detected_mime = None
        for mime, magic_list in ALLOWED_MIME_TYPES.items():
            for magic in magic_list:
                if header.startswith(magic):
                    detected_mime = mime
                    break
            if detected_mime:
                break

        if not detected_mime:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Security validation failed: File signature does not match allowed types (PDF, JPEG, PNG, WEBP)."
            )

        # Check extension against detected MIME content
        if ext and ext not in MIME_EXTENSION_MAP.get(detected_mime, set()):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Security validation failed: File extension .{ext} does not match detected MIME content ({detected_mime})."
            )

        # Read remainder of file to enforce size and compute SHA-256
        rest = await file.read()
        full_content = header + rest
        file_size = len(full_content)

        if file_size > settings.STORAGE_MAX_FILE_SIZE_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"File exceeds maximum allowed size of {settings.STORAGE_MAX_FILE_SIZE_BYTES // (1024*1024)}MB."
            )

        sha256_hash = hashlib.sha256(full_content).hexdigest()

        driver_dir = os.path.abspath(os.path.join(self.base_dir, driver_id))
        if not driver_dir.startswith(self.base_dir):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: Directory traversal detected.")
        os.makedirs(driver_dir, exist_ok=True)

        target_ext = "pdf" if detected_mime == "application/pdf" else ("png" if detected_mime == "image/png" else ("webp" if detected_mime == "image/webp" else "jpg"))
        safe_filename = f"{document_type.lower()}_{sha256_hash[:12]}.{target_ext}"
        target_path = os.path.abspath(os.path.join(driver_dir, safe_filename))
        if not target_path.startswith(driver_dir):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: Unsafe destination path.")

        with open(target_path, "wb") as f:
            f.write(full_content)

        return (target_path, detected_mime, file_size, sha256_hash)

    async def generate_signed_url(self, storage_path: str, expires_in_seconds: int = 300) -> str:
        # Task 043: Implement signed document URLs for local private storage
        now = int(time.time())
        exp = now + expires_in_seconds
        clean_path = os.path.abspath(storage_path)
        if not clean_path.startswith(self.base_dir):
            rel_path = os.path.basename(clean_path)
        else:
            rel_path = os.path.relpath(clean_path, self.base_dir).replace("\\", "/")
        sig_payload = f"{rel_path}:{exp}".encode("utf-8")
        sig = hmac.new(settings.SECRET_KEY.encode("utf-8"), sig_payload, hashlib.sha256).hexdigest()
        encoded_rel = urllib.parse.quote(rel_path)
        return f"/api/v1/driver-onboarding/documents/download?file={encoded_rel}&expires={exp}&sig={sig}"

    async def get_document_bytes(self, storage_path: str) -> Optional[bytes]:
        clean_path = os.path.abspath(storage_path)
        if clean_path.startswith(self.base_dir) and os.path.isfile(clean_path):
            try:
                with open(clean_path, "rb") as f:
                    return f.read()
            except Exception:
                return None
        return None

    async def save_inspection_photo(self, driver_id: str, vehicle_id: str, inspection_id: str, photo_category: str, file: UploadFile) -> Tuple[str, str, int, str]:
        for identifier, name in [(driver_id, "driver_id"), (vehicle_id, "vehicle_id"), (inspection_id, "inspection_id")]:
            if not identifier or not re.match(r"^[a-zA-Z0-9_-]+$", identifier):
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid {name} format.")

        valid_categories = {"ODOMETER", "FRONT", "REAR", "LEFT_SIDE", "RIGHT_SIDE", "INTERIOR", "DAMAGE", "OTHER"}
        cat_clean = photo_category.upper().strip()
        if cat_clean not in valid_categories:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid photo category '{photo_category}'. Allowed: {', '.join(sorted(valid_categories))}")

        header = await file.read(16)
        if not header:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded inspection photo is empty.")

        detected_mime = None
        for mime, magic_list in ALLOWED_MIME_TYPES.items():
            if mime == "application/pdf":
                continue
            for magic in magic_list:
                if header.startswith(magic):
                    detected_mime = mime
                    break
            if detected_mime:
                break

        if not detected_mime:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Security validation failed: Inspection photo must be a valid JPEG, PNG, or WebP image."
            )

        rest = await file.read()
        full_content = header + rest
        file_size = len(full_content)

        if file_size < 100:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Corrupted image: file too small.")
        if file_size > settings.STORAGE_MAX_FILE_SIZE_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"Inspection photo exceeds maximum allowed size of {settings.STORAGE_MAX_FILE_SIZE_BYTES // (1024*1024)}MB."
            )

        sha256_hash = hashlib.sha256(full_content).hexdigest()

        target_dir = os.path.abspath(os.path.join(self.base_dir, "driver-vehicle-inspections", driver_id, vehicle_id, inspection_id))
        if not target_dir.startswith(self.base_dir):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: Directory traversal detected.")
        os.makedirs(target_dir, exist_ok=True)

        target_ext = "png" if detected_mime == "image/png" else ("webp" if detected_mime == "image/webp" else "jpg")
        safe_filename = f"{cat_clean.lower()}_{sha256_hash[:12]}.{target_ext}"
        target_path = os.path.abspath(os.path.join(target_dir, safe_filename))
        if not target_path.startswith(target_dir):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: Unsafe destination path.")

        with open(target_path, "wb") as f:
            f.write(full_content)

        return (target_path, detected_mime, file_size, sha256_hash)

    async def generate_signed_inspection_url(self, storage_path: str, expires_in_seconds: int = 900) -> str:
        now = int(time.time())
        exp = now + expires_in_seconds
        clean_path = os.path.abspath(storage_path)
        if not clean_path.startswith(self.base_dir):
            rel_path = os.path.basename(clean_path)
        else:
            rel_path = os.path.relpath(clean_path, self.base_dir).replace("\\", "/")
        sig_payload = f"{rel_path}:{exp}".encode("utf-8")
        sig = hmac.new(settings.SECRET_KEY.encode("utf-8"), sig_payload, hashlib.sha256).hexdigest()
        encoded_rel = urllib.parse.quote(rel_path)
        return f"/api/v1/drivers/vehicle-inspections/photos/download?file={encoded_rel}&expires={exp}&sig={sig}"

    async def get_inspection_photo_bytes(self, storage_path: str) -> Optional[bytes]:
        return await self.get_document_bytes(storage_path)

    async def save_audio_segment(self, ride_id: str, session_id: str, segment_sequence: int, encrypted_bytes: bytes) -> Tuple[str, int, str]:
        if not re.match(r"^[a-zA-Z0-9_-]+$", ride_id):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid ride identifier format.")
        if not re.match(r"^[a-zA-Z0-9_-]+$", session_id):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid session identifier format.")

        file_size = len(encrypted_bytes)
        if file_size == 0:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Encrypted audio segment cannot be empty.")
        if file_size > settings.STORAGE_MAX_FILE_SIZE_BYTES:
            raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Audio segment exceeds size limit.")

        sha256_hash = hashlib.sha256(encrypted_bytes).hexdigest()
        audio_dir = os.path.abspath(os.path.join(self.base_dir, "audio_recordings", ride_id, session_id))
        if not audio_dir.startswith(self.base_dir):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: Directory traversal detected.")
        os.makedirs(audio_dir, exist_ok=True)

        filename = f"segment_{segment_sequence:04d}.enc"
        target_path = os.path.abspath(os.path.join(audio_dir, filename))
        if not target_path.startswith(audio_dir):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: Unsafe destination path.")

        with open(target_path, "wb") as f:
            f.write(encrypted_bytes)

        return (target_path, file_size, sha256_hash)

    async def generate_signed_audio_url(self, storage_path: str, expires_in_seconds: int = 300) -> str:
        now = int(time.time())
        exp = now + expires_in_seconds
        clean_path = os.path.abspath(storage_path)
        if not clean_path.startswith(self.base_dir):
            rel_path = os.path.basename(clean_path)
        else:
            rel_path = os.path.relpath(clean_path, self.base_dir).replace("\\", "/")
        sig_payload = f"{rel_path}:{exp}".encode("utf-8")
        sig = hmac.new(settings.SECRET_KEY.encode("utf-8"), sig_payload, hashlib.sha256).hexdigest()
        encoded_rel = urllib.parse.quote(rel_path)
        return f"/api/v1/safety/audio-recordings/download?file={encoded_rel}&expires={exp}&sig={sig}"

    async def get_audio_segment_bytes(self, storage_path: str) -> Optional[bytes]:
        return await self.get_document_bytes(storage_path)

    async def purge_audio_segment(self, storage_path: str) -> bool:
        clean_path = os.path.abspath(storage_path)
        if clean_path.startswith(self.base_dir) and os.path.isfile(clean_path):
            try:
                os.remove(clean_path)
                return True
            except Exception:
                return False
        return False


class SupabaseCloudStorageProvider(StorageProvider):
    """
    Cloud object storage provider using private Supabase Storage buckets.
    Persists driver KYC files in a private bucket with fallback to local private storage.
    Never exposes public bucket URLs (Task 041).
    """
    def __init__(self, fallback: LocalPrivateStorageProvider):
        self.fallback = fallback
        self.supabase_url = os.getenv("SUPABASE_URL") or getattr(settings, "SUPABASE_URL", None)
        # Storage writes must use a server-side key, never the publishable client key.
        self.supabase_key = (
            os.getenv("SUPABASE_SERVICE_ROLE_KEY")
            or getattr(settings, "SUPABASE_SERVICE_ROLE_KEY", None)
            or os.getenv("SUPABASE_KEY")
            or getattr(settings, "SUPABASE_KEY", None)
        )
        self.bucket = "driver-documents"
        self.inspection_bucket = "driver-vehicle-inspections"
        self.audio_bucket = "ride-audio-recordings"

    def _auth_headers(self, content_type: Optional[str] = None, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        headers: Dict[str, str] = {"apikey": str(self.supabase_key)}
        # Supabase sb_secret_* keys are API keys, not JWTs. Sending them as Bearer raises Invalid JWT.
        if not str(self.supabase_key).startswith("sb_secret_"):
            headers["Authorization"] = f"Bearer {self.supabase_key}"
        if content_type:
            headers["Content-Type"] = content_type
        if extra:
            headers.update(extra)
        return headers

    @staticmethod
    def _production_requires_remote_storage() -> bool:
        return str(getattr(settings, "ENVIRONMENT", "development")).strip().lower() in {"production", "staging"}

    def _assert_remote_storage_configuration(self) -> bool:
        configured = bool((self.supabase_url or "").strip() and (self.supabase_key or "").strip())
        if not configured and self._production_requires_remote_storage():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Private document storage is not configured.",
            )
        return configured

    @staticmethod
    def _read_staged_file(path: str) -> bytes:
        with open(path, "rb") as stream:
            return stream.read()

    @staticmethod
    def _remove_staged_file(path: str) -> None:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError:
            # A cleanup failure must not replace the storage result/error.
            pass

    async def _upload_staged_file(
        self,
        *,
        local_path: str,
        bucket: str,
        object_name: str,
        mime_type: str,
        timeout: float,
    ) -> Optional[str]:
        if not self.supabase_url or not self.supabase_key:
            return None
        try:
            file_bytes = await asyncio.to_thread(self._read_staged_file, local_path)
            upload_url = (
                f"{self.supabase_url.rstrip('/')}/storage/v1/object/"
                f"{bucket}/{object_name}"
            )
            headers = self._auth_headers(
                content_type=mime_type,
                extra={"x-upsert": "true"},
            )
            response = await get_http_client().post(
                upload_url,
                content=file_bytes,
                headers=headers,
                timeout=timeout,
            )
            if response.status_code not in {200, 201}:
                raise RuntimeError(
                    f"Supabase Storage upload returned HTTP {response.status_code}."
                )
            return f"private://{bucket}/{object_name}"
        except Exception as exc:
            if self._production_requires_remote_storage():
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Private document storage is temporarily unavailable.",
                ) from exc
            return None

    async def save_driver_document(self, driver_id: str, document_type: str, file: UploadFile) -> Tuple[str, str, int, str]:
        cloud_configured = self._assert_remote_storage_configuration()
        local_path, detected_mime, file_size, sha256_hash = await self.fallback.save_driver_document(
            driver_id, document_type, file
        )
        cloud_ref: Optional[str] = None
        try:
            if cloud_configured:
                ext = (
                    "pdf" if detected_mime == "application/pdf"
                    else "png" if detected_mime == "image/png"
                    else "webp" if detected_mime == "image/webp"
                    else "jpg"
                )
                remote_object_name = (
                    f"{driver_id}/{document_type.lower()}_{sha256_hash[:12]}.{ext}"
                )
                cloud_ref = await self._upload_staged_file(
                    local_path=local_path,
                    bucket=self.bucket,
                    object_name=remote_object_name,
                    mime_type=detected_mime,
                    timeout=12.0,
                )
            if cloud_ref:
                return (cloud_ref, detected_mime, file_size, sha256_hash)
            if self._production_requires_remote_storage():
                # Never report a local ephemeral path as a completed Production upload.
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Private document storage is temporarily unavailable.",
                )
            return (local_path, detected_mime, file_size, sha256_hash)
        finally:
            if cloud_ref or self._production_requires_remote_storage():
                await asyncio.to_thread(self._remove_staged_file, local_path)

    async def generate_signed_url(self, storage_path: str, expires_in_seconds: int = 300) -> str:
        # Task 043: Implement signed download URL using Supabase Storage API
        if storage_path.startswith("private://") or f"{self.bucket}/" in storage_path:
            clean_path = storage_path.removeprefix("private://").removeprefix(f"{self.bucket}/")
            if self.supabase_url and self.supabase_key:
                try:
                    sign_url = f"{self.supabase_url.rstrip('/')}/storage/v1/object/sign/{self.bucket}/{clean_path}"
                    headers = self._auth_headers(content_type="application/json")
                    client = get_http_client()
                    resp = await client.post(sign_url, json={"expiresIn": expires_in_seconds}, headers=headers, timeout=10.0)
                    if resp.status_code == 200:
                        data = resp.json()
                        signed_suffix = data.get("signedURL")
                        if signed_suffix:
                            return f"{self.supabase_url.rstrip('/')}/storage/v1{signed_suffix}"
                except Exception:
                    pass
        return await self.fallback.generate_signed_url(storage_path, expires_in_seconds)

    async def get_document_bytes(self, storage_path: str) -> Optional[bytes]:
        if storage_path.startswith("private://") or f"{self.bucket}/" in storage_path:
            clean_path = storage_path.removeprefix("private://").removeprefix(f"{self.bucket}/")
            if self.supabase_url and self.supabase_key:
                try:
                    download_url = f"{self.supabase_url.rstrip('/')}/storage/v1/object/authenticated/{self.bucket}/{clean_path}"
                    headers = self._auth_headers()
                    client = get_http_client()
                    resp = await client.get(download_url, headers=headers, timeout=12.0)
                    if resp.status_code == 200 and resp.content:
                        return resp.content
                except Exception:
                    pass
        return await self.fallback.get_document_bytes(storage_path)

    async def save_inspection_photo(self, driver_id: str, vehicle_id: str, inspection_id: str, photo_category: str, file: UploadFile) -> Tuple[str, str, int, str]:
        cloud_configured = self._assert_remote_storage_configuration()
        local_path, detected_mime, file_size, sha256_hash = await self.fallback.save_inspection_photo(
            driver_id, vehicle_id, inspection_id, photo_category, file
        )
        cloud_ref: Optional[str] = None
        try:
            if cloud_configured:
                target_ext = (
                    "png" if detected_mime == "image/png"
                    else "webp" if detected_mime == "image/webp"
                    else "jpg"
                )
                remote_object_name = (
                    f"{driver_id}/{vehicle_id}/{inspection_id}/"
                    f"{photo_category.lower()}_{sha256_hash[:12]}.{target_ext}"
                )
                cloud_ref = await self._upload_staged_file(
                    local_path=local_path,
                    bucket=self.inspection_bucket,
                    object_name=remote_object_name,
                    mime_type=detected_mime,
                    timeout=15.0,
                )
            if cloud_ref:
                return (cloud_ref, detected_mime, file_size, sha256_hash)
            if self._production_requires_remote_storage():
                # Do not let a missing private bucket masquerade as an uploaded photo.
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Private inspection-photo storage is temporarily unavailable.",
                )
            return (local_path, detected_mime, file_size, sha256_hash)
        finally:
            if cloud_ref or self._production_requires_remote_storage():
                await asyncio.to_thread(self._remove_staged_file, local_path)

    async def generate_signed_inspection_url(self, storage_path: str, expires_in_seconds: int = 900) -> str:
        if storage_path.startswith("private://") or f"{self.inspection_bucket}/" in storage_path:
            clean_path = storage_path.removeprefix("private://").removeprefix(f"{self.inspection_bucket}/")
            if self.supabase_url and self.supabase_key:
                try:
                    sign_url = f"{self.supabase_url.rstrip('/')}/storage/v1/object/sign/{self.inspection_bucket}/{clean_path}"
                    headers = self._auth_headers(content_type="application/json")
                    client = get_http_client()
                    resp = await client.post(sign_url, json={"expiresIn": expires_in_seconds}, headers=headers, timeout=10.0)
                    if resp.status_code == 200:
                        data = resp.json()
                        signed_suffix = data.get("signedURL")
                        if signed_suffix:
                            return f"{self.supabase_url.rstrip('/')}/storage/v1{signed_suffix}"
                except Exception:
                    pass
        return await self.fallback.generate_signed_inspection_url(storage_path, expires_in_seconds)

    async def get_inspection_photo_bytes(self, storage_path: str) -> Optional[bytes]:
        if storage_path.startswith("private://") or f"{self.inspection_bucket}/" in storage_path:
            clean_path = storage_path.removeprefix("private://").removeprefix(f"{self.inspection_bucket}/")
            if self.supabase_url and self.supabase_key:
                try:
                    download_url = f"{self.supabase_url.rstrip('/')}/storage/v1/object/authenticated/{self.inspection_bucket}/{clean_path}"
                    headers = self._auth_headers()
                    client = get_http_client()
                    resp = await client.get(download_url, headers=headers, timeout=15.0)
                    if resp.status_code == 200 and resp.content:
                        return resp.content
                except Exception:
                    pass
        return await self.fallback.get_inspection_photo_bytes(storage_path)

    async def save_audio_segment(self, ride_id: str, session_id: str, segment_sequence: int, encrypted_bytes: bytes) -> Tuple[str, int, str]:
        local_path, file_size, sha256_hash = await self.fallback.save_audio_segment(ride_id, session_id, segment_sequence, encrypted_bytes)
        if self.supabase_url and self.supabase_key:
            try:
                remote_object_name = f"{ride_id}/{session_id}/segment_{segment_sequence:04d}.enc"
                upload_url = f"{self.supabase_url.rstrip('/')}/storage/v1/object/{self.audio_bucket}/{remote_object_name}"
                headers = self._auth_headers(content_type="application/octet-stream", extra={"x-upsert": "true"})
                client = get_http_client()
                resp = await client.post(upload_url, content=encrypted_bytes, headers=headers, timeout=15.0)
                if resp.status_code in [200, 201]:
                    cloud_ref = f"private://{self.audio_bucket}/{remote_object_name}"
                    return (cloud_ref, file_size, sha256_hash)
            except Exception:
                pass
        return (local_path, file_size, sha256_hash)

    async def generate_signed_audio_url(self, storage_path: str, expires_in_seconds: int = 300) -> str:
        if storage_path.startswith("private://") or f"{self.audio_bucket}/" in storage_path:
            clean_path = storage_path.removeprefix("private://").removeprefix(f"{self.audio_bucket}/")
            if self.supabase_url and self.supabase_key:
                try:
                    sign_url = f"{self.supabase_url.rstrip('/')}/storage/v1/object/sign/{self.audio_bucket}/{clean_path}"
                    headers = self._auth_headers(content_type="application/json")
                    client = get_http_client()
                    resp = await client.post(sign_url, json={"expiresIn": expires_in_seconds}, headers=headers, timeout=10.0)
                    if resp.status_code == 200:
                        data = resp.json()
                        signed_suffix = data.get("signedURL")
                        if signed_suffix:
                            return f"{self.supabase_url.rstrip('/')}/storage/v1{signed_suffix}"
                except Exception:
                    pass
        return await self.fallback.generate_signed_audio_url(storage_path, expires_in_seconds)

    async def get_audio_segment_bytes(self, storage_path: str) -> Optional[bytes]:
        if storage_path.startswith("private://") or f"{self.audio_bucket}/" in storage_path:
            clean_path = storage_path.removeprefix("private://").removeprefix(f"{self.audio_bucket}/")
            if self.supabase_url and self.supabase_key:
                try:
                    download_url = f"{self.supabase_url.rstrip('/')}/storage/v1/object/authenticated/{self.audio_bucket}/{clean_path}"
                    headers = self._auth_headers()
                    client = get_http_client()
                    resp = await client.get(download_url, headers=headers, timeout=15.0)
                    if resp.status_code == 200 and resp.content:
                        return resp.content
                except Exception:
                    pass
        return await self.fallback.get_audio_segment_bytes(storage_path)

    async def purge_audio_segment(self, storage_path: str) -> bool:
        if storage_path.startswith("private://") or f"{self.audio_bucket}/" in storage_path:
            clean_path = storage_path.removeprefix("private://").removeprefix(f"{self.audio_bucket}/")
            if self.supabase_url and self.supabase_key:
                try:
                    delete_url = f"{self.supabase_url.rstrip('/')}/storage/v1/object/{self.audio_bucket}/{clean_path}"
                    headers = self._auth_headers()
                    client = get_http_client()
                    resp = await client.delete(delete_url, headers=headers, timeout=10.0)
                    if resp.status_code in [200, 204]:
                        return True
                except Exception:
                    pass
        return await self.fallback.purge_audio_segment(storage_path)


_local_storage = LocalPrivateStorageProvider(settings.STORAGE_LOCAL_DIR)
_storage_instance = SupabaseCloudStorageProvider(_local_storage)
_r2_storage_instance: Optional[StorageProvider] = None

def get_storage_provider() -> StorageProvider:
    """Return the configured private object-storage provider.

    Supabase remains the default to preserve the currently deployed behavior.
    R2 is activated only after credentials are explicitly configured in the
    backend deployment environment.
    """
    if (getattr(settings, "OBJECT_STORAGE_BACKEND", "supabase") or "supabase").lower() == "r2":
        global _r2_storage_instance
        if _r2_storage_instance is None:
            from backend.integrations.storage.r2_provider import R2StorageProvider
            _r2_storage_instance = R2StorageProvider(
                _local_storage,
                legacy_provider=_storage_instance,
            )
        return _r2_storage_instance
    return _storage_instance

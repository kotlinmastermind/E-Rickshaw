import io
from pathlib import Path

import pytest
from fastapi import HTTPException, UploadFile

from backend.core.config import settings
from backend.integrations.storage.customer_kyc import CustomerKycStorage
from backend.integrations.storage.provider import LocalPrivateStorageProvider
from backend.integrations.storage.r2_client import R2ObjectStorage
from backend.integrations.storage.r2_provider import R2StorageProvider


class FakeBody:
    def __init__(self, content: bytes):
        self.content = content

    def read(self) -> bytes:
        return self.content


class FakeS3Client:
    def __init__(self):
        self.objects = {}
        self.last_put = None
        self.last_expiry = None

    def put_object(self, **kwargs):
        self.last_put = kwargs
        self.objects[(kwargs["Bucket"], kwargs["Key"])] = kwargs["Body"]
        return {}

    def get_object(self, *, Bucket, Key):
        return {"Body": FakeBody(self.objects[(Bucket, Key)])}

    def generate_presigned_url(self, operation, *, Params, ExpiresIn):
        self.last_expiry = ExpiresIn
        return (
            "https://test-account.r2.cloudflarestorage.com/"
            f"{Params['Bucket']}/{Params['Key']}?signed=1"
        )

    def delete_object(self, *, Bucket, Key):
        self.objects.pop((Bucket, Key), None)
        return {}


@pytest.fixture
def r2_storage():
    return R2ObjectStorage(client=FakeS3Client())


@pytest.mark.asyncio
async def test_driver_document_uses_private_r2_and_removes_local_staging_file(tmp_path):
    client = FakeS3Client()
    object_storage = R2ObjectStorage(client=client)
    local = LocalPrivateStorageProvider(str(tmp_path))
    provider = R2StorageProvider(local, object_storage=object_storage)
    payload = b"%PDF-1.7 private driver licence"
    upload = UploadFile(filename="licence.pdf", file=io.BytesIO(payload))

    reference, mime, size, digest = await provider.save_driver_document(
        "driver_123", "DRIVING_LICENSE", upload
    )

    assert reference.startswith(f"r2://{settings.R2_BUCKET_DRIVER_DOCUMENTS}/drivers/driver_123/")
    assert mime == "application/pdf"
    assert size == len(payload)
    assert client.objects[(settings.R2_BUCKET_DRIVER_DOCUMENTS, reference.split("/", 3)[3])] == payload
    assert client.last_put["CacheControl"] == "private, no-store"
    assert client.last_put["Metadata"]["sha256"] == digest
    assert list(Path(tmp_path).rglob("*.pdf")) == []


@pytest.mark.asyncio
async def test_r2_document_signed_url_and_download_are_private(r2_storage):
    bucket = settings.R2_BUCKET_DRIVER_DOCUMENTS
    client = r2_storage._client()
    key = "drivers/driver-1/documents/licence.pdf"
    client.objects[(bucket, key)] = b"%PDF-1.7 payload"
    reference = f"r2://{bucket}/{key}"

    signed_url = await r2_storage.create_signed_get_url(reference, 900)
    payload = await r2_storage.get_bytes(reference)

    assert signed_url.startswith("https://test-account.r2.cloudflarestorage.com/")
    assert payload == b"%PDF-1.7 payload"
    assert client.last_expiry == 900


@pytest.mark.asyncio
async def test_r2_signed_url_expiry_is_capped_at_one_hour(r2_storage):
    client = r2_storage._client()
    reference = f"r2://{settings.R2_BUCKET_RIDE_MEDIA}/audio-recordings/ride/session/segment.enc"

    await r2_storage.create_signed_get_url(reference, 24 * 60 * 60)

    assert client.last_expiry == 3600


@pytest.mark.asyncio
async def test_r2_rejects_public_bucket_references(r2_storage):
    reference = f"r2://{settings.R2_BUCKET_PUBLIC_ASSETS}/logo.png"

    with pytest.raises(HTTPException) as error:
        await r2_storage.create_signed_get_url(reference)

    assert error.value.status_code == 400


@pytest.mark.asyncio
async def test_r2_upload_failure_is_not_written_to_local_fallback(tmp_path):
    class FailingS3Client(FakeS3Client):
        def put_object(self, **kwargs):
            raise OSError("simulated outage")

    local = LocalPrivateStorageProvider(str(tmp_path))
    provider = R2StorageProvider(
        local,
        object_storage=R2ObjectStorage(client=FailingS3Client()),
    )
    upload = UploadFile(filename="licence.pdf", file=io.BytesIO(b"%PDF-1.7 payload"))

    with pytest.raises(HTTPException) as error:
        await provider.save_driver_document("driver_123", "DRIVING_LICENSE", upload)

    assert error.value.status_code == 503
    assert list(Path(tmp_path).rglob("*.pdf")) == []


@pytest.mark.asyncio
async def test_customer_kyc_r2_upload_sign_and_delete_are_private(monkeypatch):
    from backend.core.config import settings

    monkeypatch.setattr(settings, "OBJECT_STORAGE_BACKEND", "r2")
    client = FakeS3Client()
    storage = CustomerKycStorage(object_storage=R2ObjectStorage(client=client))
    content = b"%PDF-1.7 customer identity document"

    reference = await storage.upload(
        user_id="customer-1",
        document_id="doc-1",
        extension="pdf",
        mime_type="application/pdf",
        content=content,
    )
    signed_url = await storage.create_signed_url(reference, expires_in_seconds=60)

    assert reference.startswith(f"r2://{settings.R2_BUCKET_CUSTOMER_DOCUMENTS}/customers/customer-1/kyc/")
    assert client.last_put["CacheControl"] == "private, no-store"
    assert signed_url.startswith("https://test-account.r2.cloudflarestorage.com/")

    await storage.delete(reference)
    assert client.objects == {}


@pytest.mark.asyncio
async def test_customer_kyc_refuses_public_assets_bucket(monkeypatch):
    monkeypatch.setattr(settings, "OBJECT_STORAGE_BACKEND", "r2")
    monkeypatch.setattr(settings, "R2_BUCKET_CUSTOMER_DOCUMENTS", settings.R2_BUCKET_PUBLIC_ASSETS)
    storage = CustomerKycStorage(object_storage=R2ObjectStorage(client=FakeS3Client()))

    with pytest.raises(HTTPException) as error:
        await storage.upload(
            user_id="customer-1",
            document_id="doc-1",
            extension="pdf",
            mime_type="application/pdf",
            content=b"%PDF-1.7 content",
        )

    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_customer_kyc_keeps_old_supabase_references_usable_in_r2_mode(monkeypatch):
    from backend.integrations.storage.customer_kyc import CustomerKycStorage

    monkeypatch.setattr(settings, "OBJECT_STORAGE_BACKEND", "r2")
    monkeypatch.setattr(settings, "SUPABASE_URL", "https://legacy.supabase.example")
    monkeypatch.setattr(settings, "SUPABASE_SERVICE_ROLE_KEY", "legacy-test-key")
    storage = CustomerKycStorage(object_storage=R2ObjectStorage(client=FakeS3Client()))

    async def fake_assert_private_bucket(client, timeout=12.0):
        return None

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"signedURL": "/object/sign/customer-kyc-documents/file?token=legacy"}

    class FakeHttpClient:
        async def get(self, *args, **kwargs):
            return FakeResponse()

        async def post(self, *args, **kwargs):
            return FakeResponse()

        async def delete(self, *args, **kwargs):
            return FakeResponse()

    from backend.integrations.storage import customer_kyc
    monkeypatch.setattr(customer_kyc, "get_http_client", lambda: FakeHttpClient())
    monkeypatch.setattr(storage, "_assert_private_bucket", fake_assert_private_bucket)

    url = await storage.create_signed_url("private://customer-kyc-documents/customer-1/doc-1.pdf")
    assert url.startswith("https://legacy.supabase.example/storage/v1/")


@pytest.mark.asyncio
async def test_inspection_photo_and_encrypted_audio_use_private_ride_media_bucket(tmp_path):
    from backend.integrations.storage.provider import generate_compliance_placeholder_png

    client = FakeS3Client()
    local = LocalPrivateStorageProvider(str(tmp_path))
    provider = R2StorageProvider(local, object_storage=R2ObjectStorage(client=client))

    image = generate_compliance_placeholder_png()
    photo_ref, photo_mime, photo_size, photo_digest = await provider.save_inspection_photo(
        "driver-1",
        "vehicle-1",
        "inspection-1",
        "FRONT",
        UploadFile(filename="front.png", file=io.BytesIO(image)),
    )
    audio = b"encrypted-audio-payload"
    audio_ref, audio_size, audio_digest = await provider.save_audio_segment(
        "ride-1", "session-1", 2, audio
    )

    assert photo_ref.startswith(f"r2://{settings.R2_BUCKET_RIDE_MEDIA}/driver-vehicle-inspections/")
    assert photo_mime == "image/png"
    assert photo_size == len(image)
    assert photo_digest
    assert audio_ref.startswith(f"r2://{settings.R2_BUCKET_RIDE_MEDIA}/audio-recordings/")
    assert audio_size == len(audio)
    assert audio_digest
    assert await provider.get_inspection_photo_bytes(photo_ref) == image
    assert await provider.get_audio_segment_bytes(audio_ref) == audio
    assert list(Path(tmp_path).rglob("*.png")) == []


@pytest.mark.asyncio
async def test_r2_mode_keeps_legacy_driver_supabase_references_readable(tmp_path):
    from types import SimpleNamespace

    async def legacy_signed_url(path, expires_in_seconds=300):
        return "https://legacy.example/signed"

    async def legacy_bytes(path):
        return b"legacy-private-object"

    legacy = SimpleNamespace(
        generate_signed_url=legacy_signed_url,
        get_document_bytes=legacy_bytes,
        generate_signed_inspection_url=legacy_signed_url,
        get_inspection_photo_bytes=legacy_bytes,
        generate_signed_audio_url=legacy_signed_url,
        get_audio_segment_bytes=legacy_bytes,
        purge_audio_segment=lambda path: _async_true(),
    )
    provider = R2StorageProvider(
        LocalPrivateStorageProvider(str(tmp_path)),
        object_storage=R2ObjectStorage(client=FakeS3Client()),
        legacy_provider=legacy,
    )

    old_ref = "private://driver-documents/driver-1/licence.pdf"
    assert await provider.generate_signed_url(old_ref) == "https://legacy.example/signed"
    assert await provider.get_document_bytes(old_ref) == b"legacy-private-object"


async def _async_true():
    return True


@pytest.mark.asyncio
async def test_r2_backend_without_credentials_fails_closed(monkeypatch):
    monkeypatch.setattr(settings, "R2_ACCOUNT_ID", "")
    monkeypatch.setattr(settings, "R2_ACCESS_KEY_ID", "")
    monkeypatch.setattr(settings, "R2_SECRET_ACCESS_KEY", "")
    storage = R2ObjectStorage()

    with pytest.raises(HTTPException) as error:
        await storage.put_bytes(
            bucket=settings.R2_BUCKET_DRIVER_DOCUMENTS,
            key="drivers/driver-1/file.pdf",
            content=b"%PDF-1.7",
            content_type="application/pdf",
        )

    assert error.value.status_code == 503


def test_storage_provider_switch_is_explicit_and_defaults_back_to_supabase(monkeypatch):
    from backend.integrations.storage.provider import get_storage_provider
    from backend.integrations.storage.r2_provider import R2StorageProvider

    monkeypatch.setattr(settings, "OBJECT_STORAGE_BACKEND", "r2")
    assert isinstance(get_storage_provider(), R2StorageProvider)

    monkeypatch.setattr(settings, "OBJECT_STORAGE_BACKEND", "supabase")
    assert not isinstance(get_storage_provider(), R2StorageProvider)


@pytest.mark.asyncio
async def test_public_asset_upload_is_restricted_to_public_bucket_and_is_cacheable(r2_storage):
    client = r2_storage._client()
    key = "avatars/avatar-unique.webp"

    await r2_storage.put_public_bytes(
        bucket=settings.R2_BUCKET_PUBLIC_ASSETS,
        key=key,
        content=b"RIFF\x00\x00\x00\x00WEBP",
        content_type="image/webp",
        sha256="abc123",
    )

    assert client.last_put["Bucket"] == settings.R2_BUCKET_PUBLIC_ASSETS
    assert client.last_put["CacheControl"] == "public, max-age=31536000, immutable"
    assert client.objects[(settings.R2_BUCKET_PUBLIC_ASSETS, key)] == b"RIFF\x00\x00\x00\x00WEBP"


@pytest.mark.asyncio
async def test_private_upload_api_cannot_write_into_public_assets_bucket(r2_storage):
    with pytest.raises(HTTPException) as error:
        await r2_storage.put_bytes(
            bucket=settings.R2_BUCKET_PUBLIC_ASSETS,
            key="avatars/should-not-be-private-api.png",
            content=b"not-public",
            content_type="image/png",
        )
    assert error.value.status_code == 400


@pytest.mark.asyncio
async def test_profile_avatar_uses_public_r2_only_after_public_assets_flag_is_enabled(
    monkeypatch, db_session, customer_user
):
    import backend.integrations.storage.r2_client as r2_client_module
    from backend.application.services.user_governance_service import UserGovernanceService

    monkeypatch.setattr(settings, "OBJECT_STORAGE_BACKEND", "r2")
    monkeypatch.setattr(settings, "R2_PUBLIC_ASSETS_ENABLED", True)
    uploaded = {}

    class FakePublicAssetStorage:
        async def put_public_bytes(self, **kwargs):
            uploaded.update(kwargs)

    monkeypatch.setattr(r2_client_module, "R2ObjectStorage", FakePublicAssetStorage)
    service = UserGovernanceService(db_session)

    result = await service.upload_avatar(
        customer_user.id,
        UploadFile(filename="profile.jpg", file=io.BytesIO(b"\xff\xd8\xffavatar-image")),
    )

    assert uploaded["bucket"] == settings.R2_BUCKET_PUBLIC_ASSETS
    assert uploaded["key"].startswith("avatars/")
    assert uploaded["content_type"] == "image/jpeg"
    assert result["avatar_url"].startswith(settings.R2_PUBLIC_BASE_URL + "/avatars/")
    await db_session.refresh(customer_user)
    assert customer_user.avatar_url == result["avatar_url"]



@pytest.mark.asyncio
async def test_production_r2_smoke_refuses_nonproduction_and_storage_cutover(monkeypatch):
    from backend.integrations.storage.r2_production_smoke_test import run_production_smoke_test

    monkeypatch.setattr(settings, "ENVIRONMENT", "staging")
    monkeypatch.setattr(settings, "OBJECT_STORAGE_BACKEND", "supabase")
    with pytest.raises(RuntimeError, match="non-production"):
        await run_production_smoke_test(storage=object())

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "OBJECT_STORAGE_BACKEND", "r2")
    with pytest.raises(RuntimeError, match="Supabase backend"):
        await run_production_smoke_test(storage=object())


@pytest.mark.asyncio
async def test_production_r2_smoke_refuses_public_assets_and_nonproduction_buckets(monkeypatch):
    from backend.integrations.storage.r2_production_smoke_test import run_production_smoke_test

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "OBJECT_STORAGE_BACKEND", "supabase")
    monkeypatch.setattr(settings, "R2_PUBLIC_ASSETS_ENABLED", True)
    with pytest.raises(RuntimeError, match="public assets"):
        await run_production_smoke_test(storage=object())

    monkeypatch.setattr(settings, "R2_PUBLIC_ASSETS_ENABLED", False)
    monkeypatch.setattr(settings, "R2_BUCKET_RIDE_MEDIA", "vaisentra-ride-media-qa")
    with pytest.raises(RuntimeError, match="exact Production"):
        await run_production_smoke_test(storage=object())



def test_legacy_local_path_audit_reports_only_counts(tmp_path):
    from backend.integrations.storage.r2_production_smoke_test import summarize_legacy_local_paths

    storage_root = tmp_path / "uploads" / "documents"
    storage_root.mkdir(parents=True)
    existing_in_root = storage_root / "driver.pdf"
    existing_in_root.write_bytes(b"private-document")
    existing_outside = tmp_path / "old-instance" / "inspection.jpg"
    existing_outside.parent.mkdir(parents=True)
    existing_outside.write_bytes(b"private-photo")
    missing = storage_root / "missing.png"

    summary = summarize_legacy_local_paths(
        [str(existing_in_root), str(existing_outside), str(missing)],
        str(storage_root),
    )

    assert summary == {
        "total": 3,
        "present_under_storage_root": 1,
        "present_outside_storage_root": 1,
        "missing_or_unreadable": 1,
    }

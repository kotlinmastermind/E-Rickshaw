import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, UploadFile

from backend.core.config import settings
from backend.integrations.storage import provider as storage_provider_module
from backend.integrations.storage.provider import SupabaseCloudStorageProvider


class FakeLocalStorage:
    def __init__(self, root: Path):
        self.root = root
        self.calls = []

    async def save_driver_document(self, driver_id, document_type, file):
        self.calls.append(("document", driver_id, document_type))
        path = self.root / "driver-document.pdf"
        path.write_bytes(b"%PDF-1.7 private document")
        return str(path), "application/pdf", path.stat().st_size, "a" * 64

    async def save_inspection_photo(self, driver_id, vehicle_id, inspection_id, photo_category, file):
        self.calls.append(("inspection", driver_id, vehicle_id, inspection_id, photo_category))
        path = self.root / "inspection-photo.jpg"
        path.write_bytes(b"\xff\xd8\xff" + b"x" * 128)
        return str(path), "image/jpeg", path.stat().st_size, "b" * 64


class FakeHttpClient:
    def __init__(self, status_code=201):
        self.status_code = status_code
        self.calls = []

    async def post(self, url, *, content, headers, timeout):
        self.calls.append(
            {
                "url": url,
                "content": content,
                "headers": headers,
                "timeout": timeout,
            }
        )
        return SimpleNamespace(status_code=self.status_code)


@pytest.fixture
def production_supabase_config(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "SUPABASE_URL", "https://project.supabase.co")
    monkeypatch.setattr(settings, "SUPABASE_SERVICE_ROLE_KEY", "server-role-key")
    monkeypatch.setattr(settings, "SUPABASE_KEY", "")
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_URL", raising=False)


def test_provider_prefers_server_side_supabase_service_role_key(
    tmp_path, production_supabase_config
):
    provider = SupabaseCloudStorageProvider(FakeLocalStorage(tmp_path))

    assert provider.supabase_key == "server-role-key"
    headers = provider._auth_headers(content_type="application/pdf")
    assert headers["apikey"] == "server-role-key"
    assert headers["Authorization"] == "Bearer server-role-key"


def test_provider_sends_supabase_secret_key_as_apikey_without_bearer(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "SUPABASE_URL", "https://project.supabase.co")
    monkeypatch.setattr(settings, "SUPABASE_SERVICE_ROLE_KEY", "sb_secret_server_only")
    monkeypatch.setattr(settings, "SUPABASE_KEY", "")
    monkeypatch.setattr(settings, "SUPABASE_PUBLISHABLE_KEY", "sb_publishable_client_only")
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    provider = SupabaseCloudStorageProvider(FakeLocalStorage(tmp_path))

    headers = provider._auth_headers()

    assert headers == {"apikey": "sb_secret_server_only"}


@pytest.mark.asyncio
async def test_production_driver_document_upload_returns_private_reference_and_cleans_staging(
    tmp_path, monkeypatch, production_supabase_config
):
    local = FakeLocalStorage(tmp_path)
    provider = SupabaseCloudStorageProvider(local)
    http = FakeHttpClient()
    monkeypatch.setattr(storage_provider_module, "get_http_client", lambda: http)

    reference, mime, size, digest = await provider.save_driver_document(
        "driver-1",
        "DRIVING_LICENSE",
        UploadFile(filename="licence.pdf", file=io.BytesIO(b"%PDF-1.7 upload")),
    )

    assert reference == "private://driver-documents/driver-1/driving_license_aaaaaaaaaaaa.pdf"
    assert mime == "application/pdf"
    assert size > 0
    assert digest == "a" * 64
    assert http.calls[0]["url"] == (
        "https://project.supabase.co/storage/v1/object/"
        "driver-documents/driver-1/driving_license_aaaaaaaaaaaa.pdf"
    )
    assert http.calls[0]["headers"]["Authorization"] == "Bearer server-role-key"
    assert not (tmp_path / "driver-document.pdf").exists()


@pytest.mark.asyncio
async def test_production_inspection_upload_uses_private_bucket_and_cleans_staging(
    tmp_path, monkeypatch, production_supabase_config
):
    local = FakeLocalStorage(tmp_path)
    provider = SupabaseCloudStorageProvider(local)
    http = FakeHttpClient()
    monkeypatch.setattr(storage_provider_module, "get_http_client", lambda: http)

    reference, mime, size, digest = await provider.save_inspection_photo(
        "driver-1",
        "vehicle-2",
        "inspection-3",
        "FRONT",
        UploadFile(filename="front.jpg", file=io.BytesIO(b"image")),
    )

    assert reference == (
        "private://driver-vehicle-inspections/"
        "driver-1/vehicle-2/inspection-3/front_bbbbbbbbbbbb.jpg"
    )
    assert mime == "image/jpeg"
    assert size > 0
    assert digest == "b" * 64
    assert "driver-vehicle-inspections/" in http.calls[0]["url"]
    assert not (tmp_path / "inspection-photo.jpg").exists()


@pytest.mark.asyncio
async def test_production_upload_failure_returns_503_and_removes_staged_file(
    tmp_path, monkeypatch, production_supabase_config
):
    local = FakeLocalStorage(tmp_path)
    provider = SupabaseCloudStorageProvider(local)
    http = FakeHttpClient(status_code=404)
    monkeypatch.setattr(storage_provider_module, "get_http_client", lambda: http)

    with pytest.raises(HTTPException) as error:
        await provider.save_inspection_photo(
            "driver-1",
            "vehicle-2",
            "inspection-3",
            "FRONT",
            UploadFile(filename="front.jpg", file=io.BytesIO(b"image")),
        )

    assert error.value.status_code == 503
    assert not (tmp_path / "inspection-photo.jpg").exists()


@pytest.mark.asyncio
async def test_production_missing_storage_credentials_fails_before_local_write(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "SUPABASE_URL", "")
    monkeypatch.setattr(settings, "SUPABASE_SERVICE_ROLE_KEY", "")
    monkeypatch.setattr(settings, "SUPABASE_KEY", "")
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    local = FakeLocalStorage(tmp_path)
    provider = SupabaseCloudStorageProvider(local)

    with pytest.raises(HTTPException) as error:
        await provider.save_driver_document(
            "driver-1",
            "DRIVING_LICENSE",
            UploadFile(filename="licence.pdf", file=io.BytesIO(b"%PDF-1.7 upload")),
        )

    assert error.value.status_code == 503
    assert local.calls == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_development_keeps_local_fallback_when_supabase_is_not_configured(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "SUPABASE_URL", "")
    monkeypatch.setattr(settings, "SUPABASE_SERVICE_ROLE_KEY", "")
    monkeypatch.setattr(settings, "SUPABASE_KEY", "")
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    local = FakeLocalStorage(tmp_path)
    provider = SupabaseCloudStorageProvider(local)

    reference, mime, size, digest = await provider.save_driver_document(
        "driver-1",
        "DRIVING_LICENSE",
        UploadFile(filename="licence.pdf", file=io.BytesIO(b"%PDF-1.7 upload")),
    )

    assert reference == str(tmp_path / "driver-document.pdf")
    assert mime == "application/pdf"
    assert size > 0
    assert digest == "a" * 64
    assert (tmp_path / "driver-document.pdf").exists()



@pytest.mark.asyncio
async def test_production_supabase_storage_smoke_refuses_nonproduction(monkeypatch):
    from backend.integrations.storage.supabase_production_smoke_test import (
        run_supabase_storage_smoke_test,
    )

    monkeypatch.setattr(settings, "ENVIRONMENT", "staging")
    monkeypatch.setattr(settings, "OBJECT_STORAGE_BACKEND", "supabase")

    with pytest.raises(RuntimeError, match="non-production"):
        await run_supabase_storage_smoke_test()


@pytest.mark.asyncio
async def test_production_supabase_storage_smoke_refuses_r2_backend(monkeypatch):
    from backend.integrations.storage.supabase_production_smoke_test import (
        run_supabase_storage_smoke_test,
    )

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "OBJECT_STORAGE_BACKEND", "r2")

    with pytest.raises(RuntimeError, match="OBJECT_STORAGE_BACKEND=supabase"):
        await run_supabase_storage_smoke_test()


@pytest.mark.asyncio
async def test_production_supabase_storage_smoke_requires_real_supabase_provider(monkeypatch):
    from backend.integrations.storage.supabase_production_smoke_test import (
        run_supabase_storage_smoke_test,
    )

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "OBJECT_STORAGE_BACKEND", "supabase")

    with pytest.raises(RuntimeError, match="did not resolve the Supabase provider"):
        await run_supabase_storage_smoke_test(storage=object())

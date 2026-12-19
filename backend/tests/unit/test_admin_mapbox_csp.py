import pytest
from httpx import AsyncClient, ASGITransport

from backend.main import ADMIN_CSP_HEADER, app
from backend.core.config import settings


def _parse_csp(header: str) -> dict[str, list[str]]:
    directives: dict[str, list[str]] = {}
    for part in header.split(";"):
        tokens = part.strip().split()
        if tokens:
            directives[tokens[0]] = tokens[1:]
    return directives


def test_admin_csp_header_allows_mapbox_gl_without_unsafe_eval_or_wildcards():
    directives = _parse_csp(ADMIN_CSP_HEADER)

    assert "https://api.mapbox.com" in directives["script-src"]
    assert "https://api.mapbox.com" in directives["style-src"]
    assert "https://cdn.tailwindcss.com" not in directives["script-src"]
    assert "blob:" in directives["worker-src"]
    assert "blob:" in directives["child-src"]
    assert "'none'" in directives["frame-ancestors"]
    assert "'self'" in directives["base-uri"]

    for values in directives.values():
        assert "'unsafe-eval'" not in values
        assert "*" not in values


@pytest.mark.asyncio
async def test_admin_html_serves_mapbox_csp_and_security_headers():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/admin")

    assert response.status_code == 200
    assert response.headers.get("x-content-type-options") == "nosniff"
    assert response.headers.get("x-frame-options") == "DENY"

    csp = response.headers.get("content-security-policy", "")
    directives = _parse_csp(csp)
    assert "https://api.mapbox.com" in directives.get("script-src", [])
    assert "https://api.mapbox.com" in directives.get("style-src", [])
    assert "blob:" in directives.get("worker-src", [])
    assert "blob:" in directives.get("child-src", [])


@pytest.mark.asyncio
async def test_location_config_exposes_only_public_mapbox_token_and_secure_osm_tile_template(monkeypatch):
    monkeypatch.setattr(settings, "MAPBOX_PUBLIC_TOKEN", "pk.test_public_token_only")
    monkeypatch.setattr(settings, "MAPBOX_SECRET_TOKEN", "sk.test_secret_token_never_expose")
    monkeypatch.setattr(
        settings,
        "OSM_VECTOR_TILE_TEMPLATE",
        "https://tiles.example.test/india/{z}/{x}/{y}",
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/location/config")

    assert response.status_code == 200
    body = response.json()
    assert body["mapbox_public_token"] == "pk.test_public_token_only"
    assert body["osm_vector_tile_template"] == "https://tiles.example.test/india/{z}/{x}/{y}"
    monkeypatch.setattr(settings, "OSM_VECTOR_TILE_TEMPLATE", "http://unsafe.example.test/{z}/{x}/{y}")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        insecure_response = await client.get("/api/v1/location/config")
    assert insecure_response.json()["osm_vector_tile_template"] == ""
    serialized = response.text
    assert "sk." not in serialized
    assert "MAPBOX_DOWNLOADS_TOKEN" not in serialized


@pytest.mark.asyncio
async def test_admin_uses_locally_compiled_tailwind_asset():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        html_response = await client.get("/admin")
        css_response = await client.get("/static/admin/tailwind.css")

    assert html_response.status_code == 200
    assert "cdn.tailwindcss.com" not in html_response.text
    assert '/static/admin/tailwind.css' in html_response.text
    assert css_response.status_code == 200
    assert "text-cyan-glow" in css_response.text
    assert ".bg-obsidian" in css_response.text


@pytest.mark.asyncio
async def test_admin_application_assets_are_served_as_same_origin_static_files():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        html_response = await client.get("/admin")
        script_response = await client.get("/static/admin/admin.js")
        style_response = await client.get("/static/admin/admin.css")

    assert html_response.status_code == 200
    assert '/static/admin/admin.js' in html_response.text
    assert '/static/admin/admin.css' in html_response.text
    assert script_response.status_code == 200
    assert "window.switchTab = switchTab;" in script_response.text
    assert style_response.status_code == 200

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
    assert "'none'" in directives["object-src"]
    assert "'self'" in directives["form-action"]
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
    assert response.headers.get("permissions-policy") == "camera=(), geolocation=(self), usb=()"
    assert response.headers.get("cross-origin-opener-policy") == "same-origin-allow-popups"
    assert response.headers.get("cross-origin-resource-policy") == "same-site"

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
    assert 'lucide@1.96.0/dist/umd/lucide.min.js' in html_response.text
    assert 'integrity="sha384-6n2K1DrzgWGGSk27MMcdlTM9vJMWP+SZztsVIlnZ2UIApwUc+mJq8Ql2Z9g+QopV"' in html_response.text
    assert 'integrity="sha384-GTsgKcJXGSkBp0M68qpxkz9XovzVH0PwSrjYONvkn3tXtySOSq+a14bG2gVJHwQG"' in html_response.text
    assert 'crossorigin="anonymous"' in html_response.text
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


def test_managed_environment_security_headers_and_sensitive_cache_policy(monkeypatch):
    from starlette.requests import Request
    from starlette.responses import Response
    from backend.main import _apply_security_headers

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "path": "/api/v1/admin/audit-logs",
        "raw_path": b"/api/v1/admin/audit-logs",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 1234),
        "server": ("api.example.test", 443),
    }
    response = Response(content="{}", media_type="application/json")
    _apply_security_headers(Request(scope), response)

    assert response.headers["strict-transport-security"] == "max-age=31536000"
    assert response.headers["x-permitted-cross-domain-policies"] == "none"
    assert response.headers["cache-control"] == "no-store, private"
    assert response.headers["pragma"] == "no-cache"


def test_development_environment_does_not_emit_hsts(monkeypatch):
    from starlette.requests import Request
    from starlette.responses import Response
    from backend.main import _apply_security_headers

    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/health/live",
        "raw_path": b"/health/live",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 1234),
        "server": ("testserver", 80),
    }
    response = Response(content="{}", media_type="application/json")
    _apply_security_headers(Request(scope), response)
    assert "strict-transport-security" not in response.headers



@pytest.mark.asyncio
async def test_swagger_docs_uses_nonce_csp_pinned_integrity_assets_and_no_store():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        response = await client.get("/docs")
        redirect = await client.get("/docs/oauth2-redirect")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"
    assert response.headers["pragma"] == "no-cache"
    csp = response.headers["content-security-policy"]
    directives = _parse_csp(csp)
    assert "script-src 'self' 'nonce-" in csp
    assert "'unsafe-inline'" not in directives["script-src"]
    assert "'unsafe-inline'" not in directives["style-src"]
    assert directives["style-src"] == ["'self'", "https://cdn.jsdelivr.net"]
    assert directives["style-src-attr"] == ["'unsafe-inline'"]
    assert "https://cdn.jsdelivr.net" in csp
    assert 'swagger-ui-dist@5.36.0/swagger-ui-bundle.js' in response.text
    assert 'integrity="sha384-fUpRgC19yPykTqzdrUbdAg8NTiu16NEKf9U12J+IJWCg8/1mEI8f2+PEIz60Wyd+"' in response.text
    assert 'integrity="sha384-z/AtSaOHGn5MJ5auAHXUypohywlIWLBZo1jeGmhdpVIbCnFhxAH92cwdV41oyINc"' in response.text
    assert 'nonce=' in response.text
    assert redirect.status_code == 200
    assert "script-src 'nonce-" in redirect.headers["content-security-policy"]
    assert 'nonce=' in redirect.text


@pytest.mark.asyncio
async def test_unknown_sitemap_xml_does_not_fall_back_to_admin_spa():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/sitemap.xml")

    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}
    assert "<html" not in response.text.lower()


@pytest.mark.asyncio
async def test_openapi_schema_is_not_shared_cacheable():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/openapi.json")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"

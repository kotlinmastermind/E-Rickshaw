from types import SimpleNamespace

from backend.core.config import settings
from backend.infrastructure.security.rate_limiter import (
    _is_trusted_proxy_ip,
    extract_client_ip,
)


def _request(peer_ip: str, headers: dict[str, str]):
    return SimpleNamespace(
        client=SimpleNamespace(host=peer_ip),
        headers=headers,
    )


def test_cloudflare_peer_uses_verified_cf_connecting_ip():
    request = _request(
        "104.16.10.20",
        {
            "cf-connecting-ip": "203.0.113.45",
            "x-forwarded-for": "198.51.100.8, 203.0.113.45",
        },
    )
    assert extract_client_ip(request) == "203.0.113.45"


def test_direct_origin_request_cannot_spoof_cloudflare_connecting_ip():
    request = _request(
        "203.0.113.9",
        {
            "cf-connecting-ip": "198.51.100.99",
            "x-forwarded-for": "198.51.100.99",
        },
    )
    assert extract_client_ip(request) == "203.0.113.9"


def test_custom_trusted_proxy_list_overrides_cloudflare_defaults(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "10.0.0.0/8")
    assert _is_trusted_proxy_ip("10.2.3.4")
    assert not _is_trusted_proxy_ip("104.16.10.20")


def test_wildcard_is_not_accepted_as_trusted_proxy(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "*")
    assert not _is_trusted_proxy_ip("203.0.113.10")



def test_verified_edge_token_allows_client_ip_through_render_ingress(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "REQUIRE_EDGE_ORIGIN_AUTH", True)
    monkeypatch.setattr(settings, "EDGE_ORIGIN_AUTH_TOKEN", "c" * 96)
    request = _request(
        "10.20.30.40",
        {
            "cf-connecting-ip": "203.0.113.55",
            "x-vaisentra-origin-auth": "c" * 96,
        },
    )
    assert extract_client_ip(request) == "203.0.113.55"


def test_unverified_edge_token_cannot_spoof_client_ip_through_render_ingress(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "REQUIRE_EDGE_ORIGIN_AUTH", True)
    monkeypatch.setattr(settings, "EDGE_ORIGIN_AUTH_TOKEN", "c" * 96)
    request = _request(
        "10.20.30.40",
        {
            "cf-connecting-ip": "203.0.113.55",
            "x-vaisentra-origin-auth": "wrong",
            "x-forwarded-for": "203.0.113.55",
        },
    )
    assert extract_client_ip(request) == "10.20.30.40"

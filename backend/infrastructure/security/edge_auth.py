"""Shared Cloudflare-to-origin authentication for HTTP and WebSocket handshakes."""
from __future__ import annotations

import hmac
from collections.abc import Mapping

from backend.core.config import settings

EDGE_AUTH_HEADER = "x-vaisentra-origin-auth"
EDGE_AUTH_HEALTH_PATHS = frozenset({"/health/live"})


def edge_auth_required() -> bool:
    """Return true only when the environment explicitly enables edge auth."""
    return (
        settings.ENVIRONMENT == "production"
        and settings.REQUIRE_EDGE_ORIGIN_AUTH
    )


def is_trusted_edge_request(headers: Mapping[str, str]) -> bool:
    """Verify the static edge token without accepting client-supplied alternatives."""
    if not edge_auth_required():
        return True

    expected = (settings.EDGE_ORIGIN_AUTH_TOKEN or "").strip()
    supplied = (headers.get(EDGE_AUTH_HEADER) or "").strip()
    if len(expected) < 64 or len(supplied) != len(expected):
        return False
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))

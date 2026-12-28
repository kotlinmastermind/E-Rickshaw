"""Structured, privacy-conscious security events for log drains and SIEM ingestion."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import Request

logger = logging.getLogger("security.events")


def emit_security_event(
    request: Request,
    *,
    event_type: str,
    status_code: int,
    severity: str = "warning",
) -> dict[str, Any]:
    """Emit one structured event without request bodies, tokens, or query strings.

    Render/Cloudflare log drains can forward the JSON payload to a SIEM. Client IP
    extraction honours forwarding headers only for configured trusted proxies.
    """
    from backend.infrastructure.security.rate_limiter import extract_client_ip

    actor = getattr(request.state, "user", None)
    user_agent = request.headers.get("user-agent", "")
    correlation_id = getattr(request.state, "correlation_id", None)

    event: dict[str, Any] = {
        "schema_version": 1,
        "event": "security_event",
        "event_type": event_type[:64],
        "severity": severity[:16],
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "status_code": int(status_code),
        "method": (request.method or "UNKNOWN").upper()[:12],
        "path": (request.url.path or "/")[:512],
        "client_ip": extract_client_ip(request),
        "user_id": str(getattr(actor, "id", ""))[:128] or None,
        "user_agent": user_agent[:256] or None,
        "correlation_id": str(correlation_id)[:64] if correlation_id else None,
    }
    logger.warning("SECURITY_EVENT %s", json.dumps(event, separators=(",", ":"), sort_keys=True))
    return event

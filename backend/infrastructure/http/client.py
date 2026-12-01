"""Shared lifecycle-managed HTTPX AsyncClient with connection pooling and loop-change safety."""
from __future__ import annotations

import asyncio
import importlib.util
import logging
import weakref
from typing import Optional

import httpx

logger = logging.getLogger("infrastructure.http.client")

_HTTP2_AVAILABLE: bool = importlib.util.find_spec("h2") is not None
_DEFAULT_LIMITS = httpx.Limits(max_connections=100, max_keepalive_connections=30)
_DEFAULT_TIMEOUT = httpx.Timeout(connect=3.0, read=10.0, write=5.0, pool=5.0)
_ORIGINAL_ASYNC_CLIENT = httpx.AsyncClient

_client: Optional[httpx.AsyncClient] = None
_client_loop_ref: Optional[weakref.ReferenceType[asyncio.AbstractEventLoop]] = None


def _get_running_loop_or_none() -> Optional[asyncio.AbstractEventLoop]:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def get_http_client() -> httpx.AsyncClient:
    """
    Return a shared pooled httpx.AsyncClient bound to the active event loop.
    Safely recreates the client if the event loop changes (e.g., pytest / TestClient).
    """
    global _client, _client_loop_ref

    # Respect test monkeypatches on httpx.AsyncClient directly.
    if httpx.AsyncClient is not _ORIGINAL_ASYNC_CLIENT:
        try:
            return httpx.AsyncClient(
                http2=_HTTP2_AVAILABLE,
                limits=_DEFAULT_LIMITS,
                timeout=_DEFAULT_TIMEOUT,
            )
        except TypeError:
            return httpx.AsyncClient()

    current_loop = _get_running_loop_or_none()
    cached_loop = _client_loop_ref() if _client_loop_ref is not None else None

    needs_recreate = (
        _client is None
        or _client.is_closed
        or (current_loop is not None and cached_loop is not current_loop)
        or (current_loop is None and cached_loop is not None)
    )

    if needs_recreate:
        old_client = _client
        old_loop = cached_loop
        if old_client is not None and not old_client.is_closed:
            if old_loop is not None and not old_loop.is_closed() and old_loop is current_loop:
                try:
                    old_loop.create_task(old_client.aclose())
                except Exception:
                    pass

        _client = httpx.AsyncClient(
            http2=_HTTP2_AVAILABLE,
            limits=_DEFAULT_LIMITS,
            timeout=_DEFAULT_TIMEOUT,
        )
        _client_loop_ref = weakref.ref(current_loop) if current_loop is not None else None

    return _client


async def close_http_client() -> None:
    """Gracefully close the shared httpx.AsyncClient on application shutdown."""
    global _client, _client_loop_ref

    client = _client
    cached_loop = _client_loop_ref() if _client_loop_ref is not None else None
    _client = None
    _client_loop_ref = None

    if client is not None and not client.is_closed:
        current_loop = _get_running_loop_or_none()
        if cached_loop is None or cached_loop is current_loop:
            try:
                await client.aclose()
            except Exception as exc:
                logger.debug("Ignoring error while closing shared HTTP client: %s", exc)

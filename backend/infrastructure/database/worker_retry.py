"""Bounded retry handling for transient database connection failures in workers."""
import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

from sqlalchemy.exc import DBAPIError

T = TypeVar("T")
_RETRY_DELAYS_SECONDS = (2, 5, 15)


def is_transient_database_connection_error(exc: BaseException) -> bool:
    """Retry only transport failures or DBAPI errors SQLAlchemy marks disconnected."""
    if isinstance(exc, ConnectionError) and "connection_lost" in str(exc).lower():
        return True
    return isinstance(exc, DBAPIError) and bool(exc.connection_invalidated)


async def run_with_database_connection_retry(
    operation: Callable[[], Awaitable[T]],
    *,
    worker_name: str,
    logger: logging.Logger,
) -> T:
    """Retry a worker cycle at most three times after a transient DB disconnect."""
    for attempt in range(len(_RETRY_DELAYS_SECONDS) + 1):
        try:
            return await operation()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not is_transient_database_connection_error(exc) or attempt == len(_RETRY_DELAYS_SECONDS):
                raise
            delay = _RETRY_DELAYS_SECONDS[attempt]
            logger.warning(
                "%s database connection dropped; retrying cycle in %s seconds (attempt %s/%s)",
                worker_name,
                delay,
                attempt + 1,
                len(_RETRY_DELAYS_SECONDS),
                exc_info=True,
            )
            await asyncio.sleep(delay)
    raise RuntimeError("Unreachable database retry state")

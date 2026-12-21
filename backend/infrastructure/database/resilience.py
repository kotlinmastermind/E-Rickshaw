"""Short, bounded retries for establishing a fresh async database session.

These retries run only a read-only SELECT 1 before domain work begins. They must
not wrap financial mutations or other non-idempotent service operations.
"""
import asyncio
import logging
from collections.abc import Callable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class DatabaseSessionUnavailable(RuntimeError):
    """Raised when a worker cannot establish a usable database session."""


async def create_database_ready_session(
    session_factory: Callable[[], AsyncSession],
    *,
    logger: logging.Logger,
    worker_name: str,
    max_attempts: int = 4,
    base_delay_seconds: float = 0.5,
) -> AsyncSession:
    """Return a session after a successful SELECT 1, retrying only connection setup.

    Failed sessions are always closed before retrying. The returned session
    remains open so its warm connection can be reused by the caller's first
    business query.
    """
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1.")
    if base_delay_seconds < 0:
        raise ValueError("base_delay_seconds cannot be negative.")

    last_error: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        session = session_factory()
        try:
            await session.execute(text("SELECT 1"))
            return session
        except asyncio.CancelledError:
            await session.close()
            raise
        except Exception as exc:
            last_error = exc
            try:
                await session.close()
            except Exception:
                logger.warning(
                    "%s failed to close a database session after connection setup failed.",
                    worker_name,
                    exc_info=True,
                )

            if attempt == max_attempts:
                break

            delay = base_delay_seconds * (2 ** (attempt - 1))
            logger.warning(
                "%s database connection attempt %d/%d failed (exception_type=%s); retrying in %.1fs.",
                worker_name,
                attempt,
                max_attempts,
                type(exc).__name__,
                delay,
            )
            await asyncio.sleep(delay)

    raise DatabaseSessionUnavailable(
        f"{worker_name} could not establish a database session after {max_attempts} attempts."
    ) from last_error

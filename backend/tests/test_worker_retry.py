import logging
from unittest.mock import AsyncMock

import pytest

from backend.infrastructure.database import worker_retry


@pytest.mark.asyncio
async def test_worker_retry_recovers_after_transient_connection_drop(monkeypatch):
    operation = AsyncMock(side_effect=[ConnectionError("unexpected connection_lost() call"), "ok"])
    sleep = AsyncMock()
    monkeypatch.setattr(worker_retry.asyncio, "sleep", sleep)

    result = await worker_retry.run_with_database_connection_retry(
        operation,
        worker_name="test worker",
        logger=logging.getLogger("test.worker"),
    )

    assert result == "ok"
    assert operation.await_count == 2
    sleep.assert_awaited_once_with(2)


@pytest.mark.asyncio
async def test_worker_retry_does_not_retry_non_connection_errors(monkeypatch):
    operation = AsyncMock(side_effect=ValueError("invalid worker data"))
    sleep = AsyncMock()
    monkeypatch.setattr(worker_retry.asyncio, "sleep", sleep)

    with pytest.raises(ValueError, match="invalid worker data"):
        await worker_retry.run_with_database_connection_retry(
            operation,
            worker_name="test worker",
            logger=logging.getLogger("test.worker"),
        )

    assert operation.await_count == 1
    sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_worker_retry_stops_after_bounded_attempts(monkeypatch):
    operation = AsyncMock(side_effect=ConnectionError("unexpected connection_lost() call"))
    sleep = AsyncMock()
    monkeypatch.setattr(worker_retry.asyncio, "sleep", sleep)

    with pytest.raises(ConnectionError, match="connection_lost"):
        await worker_retry.run_with_database_connection_retry(
            operation,
            worker_name="test worker",
            logger=logging.getLogger("test.worker"),
        )

    assert operation.await_count == 4
    assert [call.args[0] for call in sleep.await_args_list] == [2, 5, 15]

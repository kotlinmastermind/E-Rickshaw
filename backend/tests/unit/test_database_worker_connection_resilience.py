import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.infrastructure.database import resilience


class FakeSession:
    def __init__(self, *, fail=False):
        self.fail = fail
        self.closed = False
        self.statements = []

    async def execute(self, statement):
        self.statements.append(str(statement))
        if self.fail:
            raise ConnectionResetError("simulated transient TLS connection reset")
        return SimpleNamespace(scalar=lambda: 1)

    async def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_database_ready_session_retries_only_connection_probe(monkeypatch):
    sessions = []

    def session_factory():
        session = FakeSession(fail=not sessions)
        sessions.append(session)
        return session

    delays = []

    async def fake_sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(resilience.asyncio, "sleep", fake_sleep)

    ready_session = await resilience.create_database_ready_session(
        session_factory,
        logger=logging.getLogger("test.database-resilience"),
        worker_name="test-worker",
        max_attempts=3,
        base_delay_seconds=0.25,
    )

    assert ready_session is sessions[1]
    assert sessions[0].closed is True
    assert ready_session.closed is False
    assert len(ready_session.statements) == 1
    assert "SELECT 1" in ready_session.statements[0]
    assert delays == [0.25]

    await ready_session.close()


@pytest.mark.asyncio
async def test_database_ready_session_closes_every_failed_session_and_stops_after_limit(monkeypatch):
    sessions = []

    def session_factory():
        session = FakeSession(fail=True)
        sessions.append(session)
        return session

    delays = []

    async def fake_sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(resilience.asyncio, "sleep", fake_sleep)

    with pytest.raises(resilience.DatabaseSessionUnavailable) as exc_info:
        await resilience.create_database_ready_session(
            session_factory,
            logger=logging.getLogger("test.database-resilience"),
            worker_name="test-worker",
            max_attempts=3,
            base_delay_seconds=0.5,
        )

    assert isinstance(exc_info.value.__cause__, ConnectionResetError)
    assert len(sessions) == 3
    assert all(session.closed for session in sessions)
    assert delays == [0.5, 1.0]


@pytest.mark.asyncio
async def test_payment_reconciliation_uses_warmed_session_and_releases_advisory_lock(monkeypatch):
    from backend.application.services import payment_reconciliation_service as reconciliation

    calls = []

    class FakeResult:
        def __init__(self, result):
            self.result = result

        def scalar(self):
            return self.result

    class FakeSession:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, statement, params=None):
            sql = str(statement)
            calls.append(("execute", sql))
            if "pg_try_advisory_lock" in sql:
                return FakeResult(True)
            if "pg_advisory_unlock" in sql:
                return FakeResult(True)
            raise AssertionError(f"Unexpected SQL: {sql}")

        async def commit(self):
            calls.append(("commit", None))

        async def close(self):
            calls.append(("close", None))

        async def invalidate(self):
            calls.append(("invalidate", None))

    session = FakeSession()
    monkeypatch.setattr(
        reconciliation,
        "create_database_ready_session",
        AsyncMock(return_value=session),
    )
    run_cycle = AsyncMock()
    monkeypatch.setattr(reconciliation, "_run_reconciliation_cycle", run_cycle)

    await reconciliation._run_reconciliation_cycle_with_lock()

    assert calls[0][0] == "execute"
    assert "pg_try_advisory_lock" in calls[0][1]
    assert run_cycle.await_count == 1
    assert calls[1][0] == "execute"
    assert "pg_advisory_unlock" in calls[1][1]
    assert ("commit", None) in calls
    assert calls[-1] == ("close", None)
    reconciliation.create_database_ready_session.assert_awaited_once()


@pytest.mark.asyncio
async def test_driver_incentive_worker_runs_settlement_once_after_database_warmup(monkeypatch):
    import asyncio
    from backend import main

    session = FakeSession()
    ready = AsyncMock(return_value=session)
    settlement = AsyncMock(return_value={"drivers_awarded": 0})
    service = SimpleNamespace(settle_daily_targets=settlement)

    monkeypatch.setattr(main, "create_database_ready_session", ready)
    monkeypatch.setattr(main, "DriverIncentiveService", lambda current_session: service)

    async def stop_after_one_cycle(_delay):
        raise asyncio.CancelledError

    monkeypatch.setattr(main.asyncio, "sleep", stop_after_one_cycle)

    with pytest.raises(asyncio.CancelledError):
        await main._run_driver_incentives_worker()

    ready.assert_awaited_once()
    settlement.assert_awaited_once()
    assert session.closed is True


def test_worker_logger_emits_info_level_markers_to_stdout(capfd):
    from backend.core.worker_logging import worker_logger

    assert worker_logger.level == logging.INFO
    assert worker_logger.propagate is False
    assert any(handler.level <= logging.INFO for handler in worker_logger.handlers)

    worker_logger.info("WORKER_LOGGING_SMOKE_TEST_MARKER")
    captured = capfd.readouterr()
    assert "WORKER_LOGGING_SMOKE_TEST_MARKER" in captured.out

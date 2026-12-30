import pytest
from unittest.mock import AsyncMock

from backend.infrastructure.cache.redis_client import RedisManager


@pytest.mark.asyncio
async def test_security_get_strict_fails_without_redis_and_never_reads_local_fallback(monkeypatch):
    manager = RedisManager()
    await manager._fallback.set("security:ips:block:test", "123", ex=60)
    monkeypatch.setattr(manager, "_get_redis", AsyncMock(return_value=None))

    with pytest.raises(ConnectionError):
        await manager.get_strict("security:ips:block:test")

    # The local cache can contain a value, but it is never trusted for security state.
    assert await manager._fallback.get("security:ips:block:test") == "123"


@pytest.mark.asyncio
async def test_security_incr_strict_fails_without_redis_and_never_increments_local_fallback(monkeypatch):
    manager = RedisManager()
    monkeypatch.setattr(manager, "_get_redis", AsyncMock(return_value=None))

    with pytest.raises(ConnectionError):
        await manager.incr_strict("security:ids:fail:test", ex=60)

    assert await manager._fallback.get("security:ids:fail:test") is None


@pytest.mark.asyncio
async def test_security_get_strict_reads_only_remote_redis(monkeypatch):
    class FakeRedis:
        async def get(self, key):
            assert key == "security:ips:block:remote"
            return "1712345678"

    manager = RedisManager()
    monkeypatch.setattr(manager, "_get_redis", AsyncMock(return_value=FakeRedis()))

    assert await manager.get_strict("security:ips:block:remote") == "1712345678"


@pytest.mark.asyncio
async def test_security_incr_strict_uses_atomic_remote_expiring_counter(monkeypatch):
    class FakeRedis:
        def __init__(self):
            self.args = None

        async def eval(self, script, numkeys, key, ttl):
            self.args = (script, numkeys, key, ttl)
            return 7

    fake = FakeRedis()
    manager = RedisManager()
    monkeypatch.setattr(manager, "_get_redis", AsyncMock(return_value=fake))

    assert await manager.incr_strict("security:ids:fail:test", ex=300) == 7
    assert fake.args == (manager.INCR_EXPIRE_LUA, 1, "security:ids:fail:test", 300)


@pytest.mark.asyncio
async def test_concurrent_first_redis_connection_shares_one_bounded_connect_attempt(monkeypatch):
    import asyncio
    import redis.asyncio as aioredis

    manager = RedisManager()
    manager.redis_url = "redis://redis.test/0"
    release_ping = asyncio.Event()

    class FakeRedis:
        async def ping(self):
            await release_ping.wait()
            return True

        async def eval(self, script, numkeys, key, ttl):
            return 1

    fake = FakeRedis()
    monkeypatch.setattr(aioredis, "from_url", lambda *args, **kwargs: fake)

    first = asyncio.create_task(manager._get_redis())
    # Let the first caller enter ping and hold the connection attempt open.
    await asyncio.sleep(0)
    second = asyncio.create_task(manager.incr_strict("ratelimit:auth:ip:test:0", ex=120))
    await asyncio.sleep(0)

    # The second strict caller must wait for the in-flight connection attempt;
    # it must not fail closed just because the first caller set reconnect backoff.
    assert not second.done()

    release_ping.set()
    assert await first is fake
    assert await second == 1
    assert manager.is_connected is True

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


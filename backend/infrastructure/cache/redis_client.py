import json
import os
import time
import asyncio
import logging
import uuid
from collections import OrderedDict
from contextlib import asynccontextmanager
from typing import Optional, Any, Dict, Tuple, Set, List, Sequence
from urllib.parse import urlparse, urlunparse
from backend.core.config import settings

logger = logging.getLogger("cache.redis")


def _redact_redis_url(url: Optional[str]) -> str:
    """Redact credentials from a Redis URL before logging."""
    if not url:
        return "<unset>"
    try:
        parsed = urlparse(url)
        if parsed.password or parsed.username:
            netloc = parsed.hostname or ""
            if parsed.port:
                netloc = f"{netloc}:{parsed.port}"
            if parsed.username:
                netloc = f"{parsed.username}:***@{netloc}"
            else:
                netloc = f"***@{netloc}"
            return urlunparse((parsed.scheme, netloc, parsed.path, "", "", ""))
        return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))
    except Exception:
        return "<redacted-redis-url>"

class CacheStats:
    def __init__(self):
        self.hits = 0
        self.misses = 0
        self.sets = 0
        self.errors = 0

    def record_hit(self):
        self.hits += 1

    def record_miss(self):
        self.misses += 1

    def record_set(self):
        self.sets += 1

    def record_error(self):
        self.errors += 1

    def to_dict(self) -> Dict[str, Any]:
        total = self.hits + self.misses
        hit_ratio = round((self.hits / total) * 100, 2) if total > 0 else 0.0
        return {
            "hits": self.hits,
            "misses": self.misses,
            "total_reads": total,
            "hit_ratio_percent": hit_ratio,
            "sets": self.sets,
            "errors": self.errors
        }

class InMemoryCacheFallback:
    """Bounded in-memory TTL cache fallback when Redis is unreachable."""
    def __init__(self, max_entries: int = 10000):
        self._max_entries = max(1, int(max_entries))
        self._store: OrderedDict[str, Tuple[Any, float]] = OrderedDict()
        self._subscribers: Dict[str, Set[asyncio.Queue]] = {}
        self._lock = asyncio.Lock()
        self._last_sweep = time.time()
        self._write_ops = 0

    def _sweep_expired_locked(self, now: float) -> None:
        expired_keys = [k for k, (_, exp) in self._store.items() if exp <= now]
        for k in expired_keys:
            del self._store[k]
        self._last_sweep = now

    def _prepare_write_locked(self, key: str, now: float) -> None:
        self._write_ops += 1
        if (now - self._last_sweep) >= 60.0 or (self._write_ops % 256 == 0) or len(self._store) >= self._max_entries:
            self._sweep_expired_locked(now)
        if key not in self._store:
            while len(self._store) >= self._max_entries:
                self._store.popitem(last=False)

    def _set_locked(self, key: str, value: Any, expires_at: float, now: float) -> None:
        self._prepare_write_locked(key, now)
        self._store[key] = (value, expires_at)
        self._store.move_to_end(key)

    async def register_subscriber(self, channel: str, queue: asyncio.Queue):
        async with self._lock:
            if channel not in self._subscribers:
                self._subscribers[channel] = set()
            self._subscribers[channel].add(queue)

    async def unregister_subscriber(self, channel: str, queue: asyncio.Queue):
        async with self._lock:
            if channel in self._subscribers:
                self._subscribers[channel].discard(queue)
                if not self._subscribers[channel]:
                    del self._subscribers[channel]

    async def publish(self, channel: str, message: str) -> int:
        async with self._lock:
            queues = list(self._subscribers.get(channel, set()))
        for q in queues:
            try:
                q.put_nowait({"type": "message", "channel": channel, "data": message})
            except Exception:
                pass
        return len(queues)

    async def get(self, key: str) -> Optional[str]:
        now = time.time()
        async with self._lock:
            if key in self._store:
                val, expires_at = self._store[key]
                if now < expires_at:
                    return val
                del self._store[key]
        return None

    async def mget(self, keys: Sequence[str]) -> List[Optional[str]]:
        if not keys:
            return []
        now = time.time()
        results: List[Optional[str]] = []
        async with self._lock:
            for key in keys:
                entry = self._store.get(key)
                if entry is not None:
                    val, expires_at = entry
                    if now < expires_at:
                        results.append(val)
                        continue
                    del self._store[key]
                results.append(None)
        return results

    async def set(self, key: str, value: str, ex: Optional[int] = None, nx: bool = False) -> bool:
        now = time.time()
        expires_at = now + (ex if ex else 86400 * 365)
        async with self._lock:
            if nx and key in self._store:
                _, exp = self._store[key]
                if now < exp:
                    return False
                del self._store[key]
            self._set_locked(key, value, expires_at, now)
        return True

    async def delete(self, key: str) -> bool:
        async with self._lock:
            if key in self._store:
                del self._store[key]
                return True
        return False

    async def delete_many(self, *keys: str) -> int:
        if not keys:
            return 0
        deleted = 0
        async with self._lock:
            for key in keys:
                if key in self._store:
                    del self._store[key]
                    deleted += 1
        return deleted

    async def incr(self, key: str, ex: Optional[int] = None) -> int:
        now = time.time()
        async with self._lock:
            entry = self._store.get(key)
            if entry is not None:
                val, exp = entry
                if now >= exp:
                    del self._store[key]
                    entry = None
            if entry is None:
                new_val = 1
                exp = now + (ex if ex and ex > 0 else 60)
            else:
                val, exp = entry
                try:
                    new_val = int(val) + 1
                except ValueError:
                    new_val = 1
            self._set_locked(key, str(new_val), exp, now)
            return new_val

    async def expire(self, key: str, seconds: int) -> bool:
        now = time.time()
        async with self._lock:
            if key in self._store:
                val, exp = self._store[key]
                if now < exp:
                    self._store[key] = (val, now + seconds)
                    self._store.move_to_end(key)
                    return True
                del self._store[key]
        return False

    async def ttl(self, key: str) -> int:
        now = time.time()
        async with self._lock:
            if key in self._store:
                _, expires_at = self._store[key]
                remaining = int(expires_at - now)
                if remaining > 0:
                    return remaining
                del self._store[key]
        return -2

    async def sadd(self, key: str, *members: str) -> int:
        now = time.time()
        async with self._lock:
            entry = self._store.get(key)
            if entry is None or now >= entry[1]:
                curr_set: Set[str] = set()
                exp = now + 86400 * 365
            else:
                curr_set, exp = entry
                if not isinstance(curr_set, set):
                    curr_set = set()
            added = 0
            for m in members:
                m_str = str(m)
                if m_str not in curr_set:
                    curr_set.add(m_str)
                    added += 1
            self._set_locked(key, curr_set, exp, now)
            return added

    async def srem(self, key: str, *members: str) -> int:
        async with self._lock:
            if key in self._store:
                curr_set, _ = self._store[key]
                if isinstance(curr_set, set):
                    removed = 0
                    for m in members:
                        m_str = str(m)
                        if m_str in curr_set:
                            curr_set.remove(m_str)
                            removed += 1
                    return removed
            return 0

    async def smembers(self, key: str) -> Set[str]:
        now = time.time()
        async with self._lock:
            if key in self._store:
                curr_set, exp = self._store[key]
                if now < exp and isinstance(curr_set, set):
                    return set(curr_set)
                elif now >= exp:
                    del self._store[key]
            return set()

    async def scard(self, key: str) -> int:
        members = await self.smembers(key)
        return len(members)

    async def exists(self, *keys: str) -> bool:
        if not keys:
            return False
        for k in keys:
            if (await self.get(k)) is not None:
                return True
        return False

    async def acquire_lock(self, key: str, token: str, timeout: int) -> bool:
        now = time.time()
        async with self._lock:
            if key in self._store:
                _, expires_at = self._store[key]
                if now < expires_at:
                    return False
                del self._store[key]
            self._set_locked(key, token, now + timeout, now)
            return True

    async def release_lock(self, key: str, token: str) -> bool:
        async with self._lock:
            if key in self._store:
                val, _ = self._store[key]
                if val == token:
                    del self._store[key]
                    return True
            return False

    async def clear(self):
        async with self._lock:
            self._store.clear()


class _FallbackPipeline:
    """Pipeline-compatible batch executor backed by InMemoryCacheFallback."""
    def __init__(self, fallback: InMemoryCacheFallback):
        self._fallback = fallback
        self._commands: List[Tuple[str, Tuple[Any, ...], Dict[str, Any]]] = []

    def _enqueue(self, method: str, *args: Any, **kwargs: Any) -> "_FallbackPipeline":
        self._commands.append((method, args, kwargs))
        return self

    def get(self, key: str) -> "_FallbackPipeline":
        return self._enqueue("get", key)

    def mget(self, keys: Sequence[str], *args: Any) -> "_FallbackPipeline":
        flat_keys = list(keys) if isinstance(keys, (list, tuple, set)) else [keys, *args]
        return self._enqueue("mget", flat_keys)

    def set(self, key: str, value: str, ex: Optional[int] = None, nx: bool = False) -> "_FallbackPipeline":
        return self._enqueue("set", key, value, ex=ex, nx=nx)

    def delete(self, *keys: str) -> "_FallbackPipeline":
        return self._enqueue("delete_many", *keys)

    def incr(self, key: str) -> "_FallbackPipeline":
        return self._enqueue("incr", key)

    def expire(self, key: str, seconds: int) -> "_FallbackPipeline":
        return self._enqueue("expire", key, seconds)

    def ttl(self, key: str) -> "_FallbackPipeline":
        return self._enqueue("ttl", key)

    def exists(self, *keys: str) -> "_FallbackPipeline":
        return self._enqueue("exists", *keys)

    def sadd(self, key: str, *members: str) -> "_FallbackPipeline":
        return self._enqueue("sadd", key, *members)

    def srem(self, key: str, *members: str) -> "_FallbackPipeline":
        return self._enqueue("srem", key, *members)

    def smembers(self, key: str) -> "_FallbackPipeline":
        return self._enqueue("smembers", key)

    def scard(self, key: str) -> "_FallbackPipeline":
        return self._enqueue("scard", key)

    async def execute(self) -> List[Any]:
        commands = self._commands
        self._commands = []
        results: List[Any] = []
        for method, args, kwargs in commands:
            fn = getattr(self._fallback, method)
            results.append(await fn(*args, **kwargs))
        return results

    async def reset(self) -> None:
        self._commands.clear()

    async def __aenter__(self) -> "_FallbackPipeline":
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        await self.reset()

_PUBSUB_SENTINEL = object()

class InMemoryPubSub:
    """In-memory PubSub fallback matching redis.asyncio PubSub interface."""
    def __init__(self, fallback: InMemoryCacheFallback):
        self.fallback = fallback
        self.channels: Set[str] = set()
        self.queue: asyncio.Queue = asyncio.Queue()
        self._closed = False

    async def subscribe(self, *channels: str):
        if self._closed:
            return
        for ch in channels:
            self.channels.add(ch)
            await self.fallback.register_subscriber(ch, self.queue)

    async def unsubscribe(self, *channels: str):
        for ch in channels:
            self.channels.discard(ch)
            await self.fallback.unregister_subscriber(ch, self.queue)

    async def get_message(self, ignore_subscribe_messages: bool = True, timeout: Optional[float] = None) -> Optional[Dict[str, Any]]:
        if self._closed:
            return None
        try:
            if timeout is not None:
                msg = await asyncio.wait_for(self.queue.get(), timeout=timeout)
            else:
                msg = await self.queue.get()
            if msg is _PUBSUB_SENTINEL:
                return None
            return msg
        except (asyncio.TimeoutError, asyncio.CancelledError):
            return None

    async def listen(self):
        while not self._closed:
            msg = await self.queue.get()
            if msg is _PUBSUB_SENTINEL:
                break
            yield msg

    async def close(self):
        self._closed = True
        for ch in list(self.channels):
            await self.fallback.unregister_subscriber(ch, self.queue)
        self.channels.clear()
        try:
            self.queue.put_nowait(_PUBSUB_SENTINEL)
        except Exception:
            pass

class RedisManager:
    """
    Production-grade Redis Client Manager with connection pooling, automatic failover
    to an in-memory TTL store, exponential reconnect backoff with jitter, distributed locks,
    and observability statistics.
    """
    def __init__(self):
        self.redis_url = getattr(settings, "REDIS_URL", None)
        self._redis = None
        self._fallback = InMemoryCacheFallback()
        self.is_connected = False
        self.stats = CacheStats()
        self._last_reconnect_attempt = 0.0
        self._reconnect_backoff = 1.0
        self._max_reconnect_backoff = 60.0
        # A single request owns each connection attempt; overlapping strict callers
        # wait for that result instead of mistaking the connect backoff for an outage.
        self._connection_attempt_in_progress = False

    async def _get_redis(self):
        if not self.redis_url:
            return None

        now = time.time()
        if self.is_connected and self._redis:
            return self._redis

        # The first caller owns the connect/ping attempt. Other concurrent callers
        # wait for that same attempt instead of returning None just because the
        # owner's reconnect-backoff timestamp is fresh. This matters for strict
        # authentication counters during worker cold-start and Redis recovery.
        if self._connection_attempt_in_progress:
            import asyncio

            deadline = time.monotonic() + 10.5  # two bounded 5-second socket timeouts + margin
            while self._connection_attempt_in_progress and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            if self.is_connected and self._redis:
                return self._redis
            return None

        # If disconnected, apply exponential backoff with jitter before retrying.
        if (now - self._last_reconnect_attempt) < self._reconnect_backoff:
            return None

        self._last_reconnect_attempt = now
        self._connection_attempt_in_progress = True
        try:
            import redis.asyncio as aioredis
            import random

            if self._redis is None:
                self._redis = aioredis.from_url(
                    self.redis_url,
                    encoding="utf-8",
                    decode_responses=True,
                    socket_connect_timeout=5.0,
                    socket_timeout=5.0,
                    max_connections=50,
                    health_check_interval=30,
                )
            await self._redis.ping()
            self.is_connected = True
            self._reconnect_backoff = 1.0
            logger.info(f"Connected/reconnected to Redis cluster at {_redact_redis_url(self.redis_url)}")
            return self._redis
        except Exception as e:
            self.is_connected = False
            import random
            jitter = random.uniform(0.1, 0.5)
            self._reconnect_backoff = min(self._max_reconnect_backoff, self._reconnect_backoff * 2) + jitter
            logger.warning(
                f"Redis unavailable ({e}). Reconnecting in {round(self._reconnect_backoff, 2)}s. "
                "Gracefully falling back to in-memory TTL cache."
            )
            return None
        finally:
            self._connection_attempt_in_progress = False

    async def get(self, key: str) -> Optional[str]:
        client = await self._get_redis()
        try:
            if client:
                val = await client.get(key)
                if val is not None:
                    self.stats.record_hit()
                    return val
                self.stats.record_miss()
                return None
        except Exception as e:
            self.stats.record_error()
            self.is_connected = False
            logger.warning(f"Redis get failed: {e}. Falling back to memory.")

        # Fallback
        val = await self._fallback.get(key)
        if val is not None:
            self.stats.record_hit()
        else:
            self.stats.record_miss()
        return val

    async def get_strict(self, key: str) -> Optional[str]:
        """Read Redis only; never trust process-local fallback for security state."""
        client = await self._get_redis()
        if client is None:
            raise ConnectionError("Redis is required for this security-sensitive read.")
        try:
            value = await client.get(key)
            if value is not None:
                self.stats.record_hit()
            else:
                self.stats.record_miss()
            return value
        except Exception:
            self.stats.record_error()
            self.is_connected = False
            raise

    async def get_json(self, key: str) -> Optional[Any]:
        raw = await self.get(key)
        if raw is not None:
            try:
                return json.loads(raw)
            except Exception:
                return raw
        return None

    async def mget(self, keys: Sequence[str]) -> List[Optional[str]]:
        if not keys:
            return []
        client = await self._get_redis()
        try:
            if client:
                vals = await client.mget(*keys)
                for val in vals:
                    if val is not None:
                        self.stats.record_hit()
                    else:
                        self.stats.record_miss()
                return list(vals)
        except Exception as e:
            self.stats.record_error()
            self.is_connected = False
            logger.warning(f"Redis mget failed: {e}. Falling back to memory.")

        vals = await self._fallback.mget(keys)
        for val in vals:
            if val is not None:
                self.stats.record_hit()
            else:
                self.stats.record_miss()
        return vals

    async def mget_json(self, keys: Sequence[str]) -> List[Optional[Any]]:
        raw_values = await self.mget(keys)
        parsed: List[Optional[Any]] = []
        for raw in raw_values:
            if raw is None:
                parsed.append(None)
                continue
            try:
                parsed.append(json.loads(raw))
            except Exception:
                parsed.append(raw)
        return parsed

    async def set(self, key: str, value: str, ex: Optional[int] = None, nx: bool = False) -> bool:
        self.stats.record_set()
        client = await self._get_redis()
        try:
            if client:
                res = await client.set(key, value, ex=ex, nx=nx)
                return bool(res)
        except Exception as e:
            self.stats.record_error()
            self.is_connected = False
            logger.warning(f"Redis set failed: {e}. Falling back to memory.")

        return await self._fallback.set(key, value, ex=ex, nx=nx)

    async def set_strict(self, key: str, value: str, ex: Optional[int] = None) -> bool:
        """Write to Redis only; never report process-local fallback as durable revocation."""
        client = await self._get_redis()
        if client is None:
            raise ConnectionError("Redis is required for this security-sensitive operation.")
        self.stats.record_set()
        stored = await client.set(key, value, ex=ex)
        if not stored:
            raise RuntimeError("Redis did not confirm the security-sensitive write.")
        return True

    async def set_nx_strict(self, key: str, value: str, ex: int) -> bool:
        """Atomically reserve a key with a TTL without using a multi-worker-unsafe fallback."""
        client = await self._get_redis()
        if client is None:
            if os.getenv("TESTING") == "1" or (getattr(settings, "ENVIRONMENT", "development") or "").lower() == "development":
                return await self._fallback.set(key, value, ex=ex, nx=True)
            raise ConnectionError("Redis is required for distributed security-sensitive reservations.")
        try:
            self.stats.record_set()
            return bool(await client.set(key, value, ex=ex, nx=True))
        except Exception:
            self.stats.record_error()
            self.is_connected = False
            raise

    async def delete_strict(self, key: str) -> bool:
        """Delete a reservation only from its authoritative Redis store."""
        client = await self._get_redis()
        if client is None:
            if os.getenv("TESTING") == "1" or (getattr(settings, "ENVIRONMENT", "development") or "").lower() == "development":
                return await self._fallback.delete(key)
            raise ConnectionError("Redis is required to release a distributed security-sensitive reservation.")
        try:
            await client.delete(key)
            return True
        except Exception:
            self.stats.record_error()
            self.is_connected = False
            raise

    async def set_json(self, key: str, value: Any, ex: Optional[int] = None) -> bool:
        return await self.set(key, json.dumps(value), ex=ex)

    async def set_json_strict(self, key: str, value: Any, ex: Optional[int] = None) -> bool:
        """Store JSON in Redis only; fail closed instead of using process-local memory."""
        client = await self._get_redis()
        if client is None:
            raise ConnectionError("Redis is required for this distributed operation.")
        self.stats.record_set()
        stored = await client.set(key, json.dumps(value), ex=ex)
        if not stored:
            raise RuntimeError("Redis did not confirm the ticket write.")
        return True

    async def consume_json_strict(self, key: str) -> Optional[Any]:
        """Atomically GET-and-delete JSON from Redis; tickets cannot be replayed."""
        client = await self._get_redis()
        if client is None:
            raise ConnectionError("Redis is required for this distributed operation.")
        raw = await client.eval(
            "local value = redis.call('GET', KEYS[1]); "
            "if value then redis.call('DEL', KEYS[1]); end; return value",
            1,
            key
        )
        if raw is None:
            return None
        return json.loads(raw)

    async def delete(self, key: str) -> bool:
        client = await self._get_redis()
        try:
            if client:
                await client.delete(key)
                return True
        except Exception as e:
            self.stats.record_error()
            self.is_connected = False
        return await self._fallback.delete(key)

    async def delete_many(self, *keys: str) -> int:
        if not keys:
            return 0
        client = await self._get_redis()
        try:
            if client:
                return int(await client.delete(*keys))
        except Exception:
            self.stats.record_error()
            self.is_connected = False
        return await self._fallback.delete_many(*keys)

    INCR_EXPIRE_LUA = """
    local current = redis.call("INCR", KEYS[1])
    if tonumber(current) == 1 and tonumber(ARGV[1]) > 0 then
        redis.call("EXPIRE", KEYS[1], tonumber(ARGV[1]))
    end
    return current
    """

    async def incr(self, key: str, ex: Optional[int] = None, expire_seconds: Optional[int] = None) -> int:
        ttl = ex if ex is not None else expire_seconds
        client = await self._get_redis()
        try:
            if client:
                if ttl is not None and int(ttl) > 0:
                    val = await client.eval(self.INCR_EXPIRE_LUA, 1, key, int(ttl))
                    return int(val)
                return int(await client.incr(key))
        except Exception:
            self.stats.record_error()
            self.is_connected = False

        return await self._fallback.incr(key, ex=ttl)

    async def incr_strict(self, key: str, ex: Optional[int] = None) -> int:
        """Atomically increment a Redis counter; fail instead of using local memory."""
        client = await self._get_redis()
        if client is None:
            raise ConnectionError("Redis is required for this security-sensitive counter.")
        try:
            ttl = int(ex) if ex is not None else 0
            if ttl > 0:
                value = await client.eval(self.INCR_EXPIRE_LUA, 1, key, ttl)
            else:
                value = await client.incr(key)
            return int(value)
        except Exception:
            self.stats.record_error()
            self.is_connected = False
            raise

    async def expire(self, key: str, seconds: int) -> bool:
        client = await self._get_redis()
        try:
            if client:
                return await client.expire(key, seconds)
        except Exception:
            self.is_connected = False
        return await self._fallback.expire(key, seconds)

    async def ttl(self, key: str) -> int:
        client = await self._get_redis()
        try:
            if client:
                return await client.ttl(key)
        except Exception:
            self.is_connected = False
        return await self._fallback.ttl(key)

    async def exists(self, *keys: str) -> bool:
        if not keys:
            return False
        client = await self._get_redis()
        try:
            if client:
                return bool(await client.exists(*keys))
        except Exception:
            self.stats.record_error()
            self.is_connected = False
        return await self._fallback.exists(*keys)

    @asynccontextmanager
    async def pipeline(self, transaction: bool = False):
        """Yield a Redis pipeline when connected, or a compatible in-memory fallback pipeline."""
        client = await self._get_redis()
        if client:
            try:
                async with client.pipeline(transaction=transaction) as pipe:
                    yield pipe
                return
            except Exception:
                self.stats.record_error()
                self.is_connected = False
                raise
        async with _FallbackPipeline(self._fallback) as pipe:
            yield pipe

    async def sadd(self, key: str, *members: str) -> int:
        client = await self._get_redis()
        try:
            if client:
                return await client.sadd(key, *members)
        except Exception as e:
            self.stats.record_error()
            self.is_connected = False
        return await self._fallback.sadd(key, *members)

    async def srem(self, key: str, *members: str) -> int:
        client = await self._get_redis()
        try:
            if client:
                return await client.srem(key, *members)
        except Exception as e:
            self.stats.record_error()
            self.is_connected = False
        return await self._fallback.srem(key, *members)

    async def smembers(self, key: str) -> Set[str]:
        client = await self._get_redis()
        try:
            if client:
                res = await client.smembers(key)
                return set(res) if res else set()
        except Exception as e:
            self.stats.record_error()
            self.is_connected = False
        return await self._fallback.smembers(key)

    async def scard(self, key: str) -> int:
        client = await self._get_redis()
        try:
            if client:
                return await client.scard(key)
        except Exception as e:
            self.stats.record_error()
            self.is_connected = False
        return await self._fallback.scard(key)

    async def publish(self, channel: str, message: Any) -> int:
        self.stats.record_set()
        client = await self._get_redis()
        msg_str = json.dumps(message) if isinstance(message, (dict, list)) else str(message)
        try:
            if client:
                return await client.publish(channel, msg_str)
        except Exception as e:
            self.stats.record_error()
            self.is_connected = False
            logger.warning(f"Redis publish failed: {e}. Falling back to in-memory topic.")

        return await self._fallback.publish(channel, msg_str)

    async def get_pubsub(self):
        """Returns a connected PubSub object (Redis PubSub or InMemoryPubSub fallback)."""
        client = await self._get_redis()
        if client and self.is_connected:
            return client.pubsub()
        return InMemoryPubSub(self._fallback)

    def pubsub(self):
        """Returns an InMemoryPubSub fallback or Redis pubsub if already connected."""
        if self.is_connected and self._redis:
            return self._redis.pubsub()
        return InMemoryPubSub(self._fallback)

    RELEASE_LOCK_LUA = """
    if redis.call("get", KEYS[1]) == ARGV[1] then
        return redis.call("del", KEYS[1])
    else
        return 0
    end
    """

    async def acquire_lock(self, key: str, token: str, timeout_seconds: int = 10) -> bool:
        client = await self._get_redis()
        try:
            if client:
                res = await client.set(key, token, nx=True, px=int(timeout_seconds * 1000))
                return bool(res)
        except Exception as e:
            logger.warning(f"Redis acquire_lock failed: {e}")
            self.is_connected = False
        if (getattr(settings, "ENVIRONMENT", "") or "").strip().lower() == "production":
            logger.error(f"Refusing local in-memory lock fallback in production for key={key}")
            return False
        return await self._fallback.acquire_lock(key, token, timeout_seconds)

    async def release_lock(self, key: str, token: str) -> bool:
        client = await self._get_redis()
        try:
            if client:
                res = await client.eval(self.RELEASE_LOCK_LUA, 1, key, token)
                return bool(res)
        except Exception as e:
            logger.warning(f"Redis release_lock failed: {e}")
            self.is_connected = False
        if (getattr(settings, "ENVIRONMENT", "") or "").strip().lower() == "production":
            logger.error(f"Refusing local in-memory lock release fallback in production for key={key}")
            return False
        return await self._fallback.release_lock(key, token)

    @asynccontextmanager
    async def distributed_lock(
        self,
        key: str,
        timeout_seconds: int = 10,
        retry_delay_seconds: float = 0.1,
        max_retries: int = 30
    ):
        """
        Distributed lock context manager protecting concurrent resource mutations.
        Ensures strict mutual exclusion across async workers and load-balanced instances.
        """
        token = str(uuid.uuid4())
        acquired = False
        for attempt in range(max_retries):
            acquired = await self.acquire_lock(key, token, timeout_seconds)
            if acquired:
                break
            await asyncio.sleep(retry_delay_seconds)

        if not acquired:
            raise TimeoutError(f"Could not acquire distributed lock for key: {key} within timeout")

        try:
            yield token
        finally:
            await self.release_lock(key, token)

    async def flushdb(self):
        """Flush both real Redis (if connected) and in-memory fallback cache."""
        client = await self._get_redis()
        if client:
            try:
                await client.flushdb()
            except Exception:
                pass
        await self._fallback.clear()

    async def health_check(self) -> Dict[str, Any]:
        """Observability health check reporting latency and backend status."""
        client = await self._get_redis()
        start = time.time()
        if client:
            try:
                await client.ping()
                latency_ms = round((time.time() - start) * 1000, 2)
                return {
                    "status": "HEALTHY",
                    "backend": "REDIS",
                    "latency_ms": latency_ms,
                    "connected": True,
                    "stats": self.stats.to_dict()
                }
            except Exception as e:
                self.is_connected = False
        return {
            "status": "DEGRADED_FALLBACK_ACTIVE",
            "backend": "IN_MEMORY_FALLBACK",
            "latency_ms": round((time.time() - start) * 1000, 2),
            "connected": False,
            "stats": self.stats.to_dict()
        }

# Global singleton
redis_client = RedisManager()

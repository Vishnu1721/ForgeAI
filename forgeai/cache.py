"""JSON cache backed by Redis when REDIS_URL is set, otherwise a bounded in-process TTL cache.

Tenant-scoped keys embed a per-tenant generation number; any write for a tenant bumps the
generation, which invalidates every cached read for that tenant without key scans.
Cache failures never break requests: Redis errors degrade to cache misses.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import OrderedDict
from typing import Any, Callable

from forgeai.config import get_settings

log = logging.getLogger("forgeai.cache")


class MemoryBackend:
    name = "memory"

    def __init__(self, max_items: int = 2048):
        self._data: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._lock = threading.Lock()
        self.max_items = max_items

    def get(self, key: str) -> str | None:
        with self._lock:
            item = self._data.get(key)
            if not item:
                return None
            expires, value = item
            if expires < time.monotonic():
                self._data.pop(key, None)
                return None
            self._data.move_to_end(key)
            return value

    def set(self, key: str, value: str, ttl: int) -> None:
        with self._lock:
            self._data[key] = (time.monotonic() + ttl, value)
            self._data.move_to_end(key)
            while len(self._data) > self.max_items:
                self._data.popitem(last=False)

    def incr(self, key: str) -> int:
        with self._lock:
            _, value = self._data.get(key, (float("inf"), "0"))
            new = int(value) + 1
            self._data[key] = (float("inf"), str(new))
            return new

    def delete(self, key: str) -> None:
        with self._lock:
            self._data.pop(key, None)

    def ping(self) -> bool:
        return True

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


class RedisBackend:
    name = "redis"

    def __init__(self, url: str):
        import redis

        self.client = redis.Redis.from_url(url, socket_timeout=0.5, socket_connect_timeout=0.5, decode_responses=True)

    def get(self, key: str) -> str | None:
        return self.client.get(key)

    def set(self, key: str, value: str, ttl: int) -> None:
        self.client.set(key, value, ex=ttl)

    def incr(self, key: str) -> int:
        return int(self.client.incr(key))

    def delete(self, key: str) -> None:
        self.client.delete(key)

    def ping(self) -> bool:
        return bool(self.client.ping())

    def clear(self) -> None:  # test helper; only clears this app's namespace
        for key in self.client.scan_iter("forgeai:*"):
            self.client.delete(key)


_backend: MemoryBackend | RedisBackend | None = None


def backend() -> MemoryBackend | RedisBackend:
    global _backend
    if _backend is None:
        url = get_settings().redis_url
        _backend = RedisBackend(url) if url else MemoryBackend()
    return _backend


def reset_backend() -> None:
    global _backend
    _backend = None


def _safe(fn: Callable, default=None):
    try:
        return fn()
    except Exception as exc:  # cache must never take the API down
        log.warning("cache unavailable: %s", type(exc).__name__)
        return default


def generation(tenant_id: int) -> int:
    value = _safe(lambda: backend().get(f"forgeai:gen:{tenant_id}"))
    return int(value) if value else 0


def bump(tenant_id: int) -> None:
    _safe(lambda: backend().incr(f"forgeai:gen:{tenant_id}"))


def tenant_key(tenant_id: int, *parts: Any) -> str:
    return ":".join(["forgeai", "t", str(tenant_id), f"g{generation(tenant_id)}", *map(str, parts)])


def get_json(key: str) -> Any | None:
    raw = _safe(lambda: backend().get(key))
    return json.loads(raw) if raw else None


def set_json(key: str, value: Any, ttl: int | None = None) -> None:
    payload = json.dumps(value, default=str)
    _safe(lambda: backend().set(key, payload, ttl or get_settings().cache_ttl_seconds))


def cached(key: str, compute: Callable[[], Any], ttl: int | None = None) -> Any:
    hit = get_json(key)
    if hit is not None:
        return hit
    value = compute()
    set_json(key, value, ttl)
    return value


def health() -> dict[str, Any]:
    b = backend()
    return {"backend": b.name, "healthy": bool(_safe(b.ping, False))}

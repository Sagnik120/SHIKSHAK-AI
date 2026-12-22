"""Cache-aside with TTLs, versioned namespaces and stampede protection.

* **Redis** when configured (shared by every replica), else a bounded
  in-process LRU. A Redis error is counted, the request recomputes, and the
  circuit breaker opens: for the next few seconds this replica uses its
  in-process LRU instead (slower hit rate, still correct, no timeouts).
* **Versioned keys**: ``rag:{corpus_version}:{sha256(query)}``. Re-indexing a
  corpus bumps its version, which orphans every old key at once (they age out
  by TTL) instead of a SCAN-and-DELETE.
* **Single flight**: on a miss for a hot key only one caller recomputes
  (``SET key NX PX``); the others wait briefly for the value to appear.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Optional

from modules.backend.src.core import metrics
from modules.backend.src.core.redis_client import get_redis, trip

logger = logging.getLogger(__name__)

_PREFIX = "shikshak:"


def stable_hash(value: Any) -> str:
    """sha256 of a normalised (whitespace/case-folded) string or JSON value."""
    if isinstance(value, str):
        raw = " ".join(value.lower().split())
    else:
        raw = json.dumps(value, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class _LocalStore:
    """Thread-safe TTL LRU used when Redis is absent."""

    def __init__(self, max_entries: int = 2048) -> None:
        self._data: "OrderedDict[str, tuple[float, bytes]]" = OrderedDict()
        self._lock = threading.Lock()
        self._max = max_entries

    def get(self, key: str) -> Optional[bytes]:
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return None
            expires, value = item
            if expires and expires < time.monotonic():
                self._data.pop(key, None)
                return None
            self._data.move_to_end(key)
            return value

    def set(self, key: str, value: bytes, ttl: Optional[float], nx: bool = False) -> bool:
        with self._lock:
            if nx:
                item = self._data.get(key)
                if item and (not item[0] or item[0] >= time.monotonic()):
                    return False
            self._data[key] = ((time.monotonic() + ttl) if ttl else 0.0, value)
            self._data.move_to_end(key)
            while len(self._data) > self._max:
                self._data.popitem(last=False)
            return True

    def delete(self, *keys: str) -> None:
        with self._lock:
            for k in keys:
                self._data.pop(k, None)

    def incr(self, key: str) -> int:
        with self._lock:
            current = int(self._data.get(key, (0.0, b"0"))[1])
            self._data[key] = (0.0, str(current + 1).encode())
            return current + 1

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


_local = _LocalStore()


class Cache:
    """A named cache (the name is the metrics label and key namespace)."""

    def __init__(self, name: str, ttl_sec: float = 300.0) -> None:
        self.name = name
        self.ttl = ttl_sec

    # -- key helpers ---------------------------------------------------------
    def key(self, *parts: Any) -> str:
        return _PREFIX + ":".join([self.name, *[str(p) for p in parts]])

    # -- raw ops with Redis-or-local fallback --------------------------------
    def _get_raw(self, key: str) -> Optional[bytes]:
        client = get_redis()
        if client is not None:
            try:
                return client.get(key)
            except Exception:
                metrics.CACHE_ERRORS.labels(self.name).inc()
                trip()
                return None  # bypass: treat as a miss, don't fall back to stale local data
        return _local.get(key)

    def _set_raw(self, key: str, value: bytes, ttl: Optional[float], nx: bool = False) -> bool:
        client = get_redis()
        if client is not None:
            try:
                px = int(ttl * 1000) if ttl else None
                return bool(client.set(key, value, px=px, nx=nx))
            except Exception:
                metrics.CACHE_ERRORS.labels(self.name).inc()
                trip()
                # For the single-flight lock, an error must mean "go ahead and
                # compute", never "wait for a holder who doesn't exist".
                return True
        return _local.set(key, value, ttl, nx=nx)

    def _delete_raw(self, *keys: str) -> None:
        client = get_redis()
        if client is not None:
            try:
                client.delete(*keys)
                return
            except Exception:
                metrics.CACHE_ERRORS.labels(self.name).inc()
                trip()
                return
        _local.delete(*keys)

    # -- public API ----------------------------------------------------------
    def get(self, key: str) -> Any:
        raw = self._get_raw(key)
        if raw is None:
            metrics.CACHE_MISSES.labels(self.name).inc()
            return None
        metrics.CACHE_HITS.labels(self.name).inc()
        try:
            return json.loads(raw)
        except (ValueError, TypeError):
            return None

    def set(self, key: str, value: Any, ttl: Optional[float] = None) -> None:
        self._set_raw(key, json.dumps(value, default=str).encode("utf-8"), ttl or self.ttl)

    def delete(self, *keys: str) -> None:
        if keys:
            self._delete_raw(*keys)

    def get_or_compute(
        self,
        key: str,
        compute: Callable[[], Any],
        ttl: Optional[float] = None,
        lock_ttl: float = 10.0,
        wait_sec: float = 5.0,
    ) -> Any:
        """Cache-aside with single-flight recompute on a miss."""
        cached = self.get(key)
        if cached is not None:
            return cached
        lock_key = key + ":lock"
        if self._set_raw(lock_key, b"1", lock_ttl, nx=True):
            try:
                value = compute()
                if value is not None:
                    self.set(key, value, ttl)
                return value
            finally:
                self._delete_raw(lock_key)
        # Someone else is computing: poll briefly for their result.
        deadline = time.monotonic() + wait_sec
        while time.monotonic() < deadline:
            time.sleep(0.02)
            raw = self._get_raw(key)
            if raw is not None:
                metrics.CACHE_HITS.labels(self.name).inc()
                return json.loads(raw)
        return compute()  # the holder died or is slow: don't block forever

    # -- versioned namespaces -------------------------------------------------
    def version(self, scope: str) -> int:
        raw = self._get_raw(self.key("ver", scope))
        try:
            return int(raw) if raw is not None else 0
        except ValueError:
            return 0

    def bump_version(self, scope: str) -> int:
        """Invalidate every key under ``scope`` in O(1)."""
        key = self.key("ver", scope)
        client = get_redis()
        if client is not None:
            try:
                return int(client.incr(key))
            except Exception:
                metrics.CACHE_ERRORS.labels(self.name).inc()
                trip()
                return 0
        return _local.incr(key)


def clear_local() -> None:
    """Testing helper: drop the in-process store."""
    _local.clear()

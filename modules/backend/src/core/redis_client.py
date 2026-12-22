"""Optional Redis connection.

Redis is an accelerator, never a single point of failure: when ``REDIS_URL``
is unset or the server is unreachable, callers get ``None`` and fall back to
in-process equivalents (cache bypass, DB-backed idempotency, local event bus).
A short circuit-breaker stops every request from paying a connect timeout
while Redis is down.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Optional

from modules.backend.src.config import settings

logger = logging.getLogger(__name__)

_client: Any = None
_lock = threading.Lock()
_down_until = 0.0
_BREAKER_SEC = 5.0
# Tests (and benchmarks) can inject a fakeredis instance.
_override: Any = None


def build_client(url: str) -> Any:
    """The app's Redis client: short timeouts and NO client-side retries.

    redis-py's default retry policy (exponential backoff) turned one failed
    call into ~5 s of waiting, per request, during an outage. Failing fast and
    letting the circuit breaker decide when to retry keeps p99 flat while
    Redis is down.
    """
    import redis  # type: ignore
    from redis.backoff import NoBackoff
    from redis.retry import Retry

    return redis.Redis.from_url(
        url,
        socket_connect_timeout=0.5,
        socket_timeout=1.0,
        health_check_interval=30,
        decode_responses=False,
        retry=Retry(NoBackoff(), 0),
    )


def set_client_override(client: Any) -> None:
    """Inject a client (e.g. ``fakeredis.FakeRedis()``); ``None`` restores env config."""
    global _override, _client, _down_until
    _override = client
    _client = None
    _down_until = 0.0


def get_redis() -> Optional[Any]:
    """Return a live client, or None when Redis is not configured / tripped."""
    global _client, _down_until
    if time.monotonic() < _down_until:
        return None  # breaker open: skip Redis entirely for a few seconds
    if _override is not None:
        return _override
    if not settings.redis_url:
        return None
    if _client is None:
        with _lock:
            if _client is None:
                try:
                    _client = build_client(settings.redis_url)
                except Exception:  # pragma: no cover - import/URL errors
                    logger.warning("Redis client could not be created; running without Redis", exc_info=True)
                    trip()
                    return None
    return _client


def trip() -> None:
    """Open the breaker: skip Redis for a few seconds after a connection error,
    so a Redis outage costs one fast failure per few seconds, not one timeout
    per request."""
    global _down_until
    _down_until = time.monotonic() + _BREAKER_SEC


def breaker_open() -> bool:
    return time.monotonic() < _down_until


def ping() -> Optional[bool]:
    """True/False when configured, None when Redis is not part of this deploy."""
    configured = bool(settings.redis_url) or _override is not None
    client = get_redis()
    if client is None:
        return False if configured else None
    try:
        return bool(client.ping())
    except Exception:
        trip()
        return False

"""Per-user token bucket for LLM-backed endpoints.

A bucket holds ``capacity`` tokens and refills continuously at
``refill_per_sec``; each request spends one. Bursts up to ``capacity`` are
allowed, sustained load is capped at the refill rate, which is what protects
a free LLM quota.

On Redis the check-and-spend is ONE Lua script, so concurrent requests on
different replicas can never both spend the last token. Without Redis an
in-process bucket gives the same behaviour for a single replica.
"""
from __future__ import annotations

import math
import threading
import time
from typing import Optional

from fastapi import Depends

from modules.backend.src.config import settings
from modules.backend.src.core import metrics
from modules.backend.src.core.errors import AppError, ErrorCode
from modules.backend.src.core.redis_client import get_redis, trip
from modules.backend.src.db.models import User
from modules.backend.src.deps import get_current_user

# KEYS[1] bucket key; ARGV: capacity, refill_per_sec, now_ms, cost
# returns {allowed (0/1), tokens_left (x1000), retry_after_ms}
TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])
local state = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(state[1])
local ts = tonumber(state[2])
if tokens == nil then tokens = capacity; ts = now end
local elapsed = math.max(0, now - ts) / 1000.0
tokens = math.min(capacity, tokens + elapsed * rate)
local allowed = 0
local retry_ms = 0
if tokens >= cost then
  tokens = tokens - cost
  allowed = 1
else
  retry_ms = math.ceil((cost - tokens) / rate * 1000)
end
redis.call('HSET', key, 'tokens', tokens, 'ts', now)
redis.call('PEXPIRE', key, math.ceil(capacity / rate * 1000) + 1000)
return {allowed, math.floor(tokens * 1000), retry_ms}
"""


class TokenBucket:
    def __init__(self, scope: str, capacity: int, refill_per_sec: float) -> None:
        self.scope = scope
        self.capacity = max(1, capacity)
        self.rate = max(1e-6, refill_per_sec)
        self._local: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()
        self._sha: Optional[str] = None

    def _take_local(self, key: str, cost: float = 1.0) -> tuple[bool, float]:
        now = time.monotonic()
        with self._lock:
            tokens, ts = self._local.get(key, (float(self.capacity), now))
            tokens = min(self.capacity, tokens + (now - ts) * self.rate)
            if tokens >= cost:
                self._local[key] = (tokens - cost, now)
                return True, 0.0
            self._local[key] = (tokens, now)
            return False, (cost - tokens) / self.rate

    def take(self, key: str, cost: float = 1.0) -> tuple[bool, float]:
        """Returns (allowed, retry_after_seconds)."""
        client = get_redis()
        if client is not None:
            try:
                rkey = f"shikshak:rl:{self.scope}:{key}"
                args = [self.capacity, self.rate, int(time.time() * 1000), cost]
                allowed, _left, retry_ms = client.eval(TOKEN_BUCKET_LUA, 1, rkey, *args)
                return bool(int(allowed)), int(retry_ms) / 1000.0
            except Exception:
                trip()  # fall through to the local bucket
        return self._take_local(key, cost)

    def reset(self) -> None:
        with self._lock:
            self._local.clear()


llm_bucket = TokenBucket(
    "llm",
    capacity=settings.llm_rate_capacity,
    refill_per_sec=settings.llm_rate_refill_per_min / 60.0,
)


def limit_llm_calls(user: User = Depends(get_current_user)) -> User:
    """FastAPI dependency: spend one LLM token for this user or 429."""
    allowed, retry_after = llm_bucket.take(user.id)
    if not allowed:
        metrics.RATE_LIMITED.labels("llm").inc()
        raise AppError(
            429, ErrorCode.RATE_LIMITED,
            "You're going a little fast for the AI tutor. Please wait a moment and try again.",
            details={"retry_after_sec": math.ceil(retry_after)},
            headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
        )
    return user

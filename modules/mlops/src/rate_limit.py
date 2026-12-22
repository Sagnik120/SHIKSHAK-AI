"""Client-side rate limiting for every outbound API call.

Inbound requests are limited per caller by the backend (deps.RateLimiter,
stored in the database so it holds across workers). This is the other side:
how fast *we* call paid / quota-limited services. Without it a burst of
learners (or a 200-page upload being checked chunk by chunk) fires dozens of
Gemini calls in a second, trips the provider's 429s, and every learner then
waits through retries.

A token bucket per provider, thread-safe (LLM calls run on executor threads):

    with limiter("gemini").slot():        # waits up to max_wait for a token
        httpx.post(...)

If no token frees up within max_wait, `RateLimited` is raised; callers treat
it exactly like a provider 429 (the Gemini adapter falls back to the offline
teacher, the guardrail judge defers to a human).

Gemini uses a SharedWindowLimiter: a hard per-minute cap counted across every
process on the machine (server + an evaluation run together cannot exceed it).
The free-tier quota is 15 requests/minute; we never exceed GEMINI_MAX_RPM = 10,
a constant in code: LLM_RATE_LIMIT_RPM can lower it, nothing can raise it.
LLM_RATE_LIMIT_MAX_WAIT_SEC sets how long a caller may wait for a slot.
"""

from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from typing import Dict, Optional


class RateLimited(RuntimeError):
    """No capacity within the allowed wait."""


def _num(key: str, default: float) -> float:
    try:
        return float(os.getenv(key, str(default)))
    except ValueError:
        return default


class TokenBucket:
    def __init__(self, name: str, per_minute: float, burst: float, max_wait_sec: float):
        self.name = name
        self.rate = max(per_minute, 0.001) / 60.0      # tokens per second
        self.capacity = max(1.0, burst)
        self.max_wait = max(0.0, max_wait_sec)
        self._tokens = self.capacity
        self._updated = time.monotonic()
        self._lock = threading.Lock()
        self.stats = {"acquired": 0, "waited": 0, "rejected": 0, "wait_ms_total": 0.0}

    def _refill(self, now: float) -> None:
        self._tokens = min(self.capacity, self._tokens + (now - self._updated) * self.rate)
        self._updated = now

    def acquire(self, max_wait: Optional[float] = None) -> float:
        """Take one token, sleeping if needed. Returns seconds waited."""
        budget = self.max_wait if max_wait is None else max_wait
        start = time.monotonic()
        while True:
            with self._lock:
                now = time.monotonic()
                self._refill(now)
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    waited = now - start
                    self.stats["acquired"] += 1
                    if waited > 0.001:
                        self.stats["waited"] += 1
                        self.stats["wait_ms_total"] += waited * 1000
                    return waited
                need = (1.0 - self._tokens) / self.rate
            if time.monotonic() - start + need > budget:
                with self._lock:
                    self.stats["rejected"] += 1
                _record(self.name, ok=False)
                raise RateLimited(f"{self.name}: rate limit reached ({self.rate * 60:.0f}/min)")
            time.sleep(min(need, 0.5))

    async def acquire_async(self, max_wait: Optional[float] = None) -> float:
        """acquire() for coroutines: waits on a worker thread, not the event loop."""
        import asyncio
        return await asyncio.to_thread(self.acquire, max_wait)

    @contextmanager
    def slot(self, max_wait: Optional[float] = None):
        waited = self.acquire(max_wait)
        if waited > 0.001:
            _record(self.name, ok=True, waited_ms=round(waited * 1000, 1))
        yield

    def describe(self) -> Dict[str, object]:
        with self._lock:
            self._refill(time.monotonic())
            return {"name": self.name, "per_minute": round(self.rate * 60, 1), "burst": self.capacity,
                    "available": round(self._tokens, 2), "max_wait_sec": self.max_wait, **self.stats}


class SharedWindowLimiter:
    """Hard cap for quota-limited LLM providers: at most `per_minute` calls in ANY
    rolling 61-second window, counted across every process on this machine.

    A token bucket allows bursts (capacity + rate in the first minute) and each
    process kept its own count, so the server and an evaluation run together
    could exceed a free-tier quota. Here every call, retries included, appends
    a timestamp to a shared file under a file lock, and waits until the window
    has room. No bursts.
    """

    WINDOW = 61.0

    def __init__(self, name: str, per_minute: float, max_wait_sec: float):
        from pathlib import Path
        self.name = name
        self.limit = max(1, int(per_minute))
        self.max_wait = max(0.0, max_wait_sec)
        root = Path(os.getenv("RATE_LIMIT_STATE_DIR", str(Path(__file__).resolve().parents[3] / "data" / ".ratelimit")))
        root.mkdir(parents=True, exist_ok=True)
        self._path = root / f"{name}.json"
        self._lock_path = root / f"{name}.lock"
        self._tlock = threading.Lock()
        self.stats = {"acquired": 0, "waited": 0, "rejected": 0, "wait_ms_total": 0.0}

    def _try(self) -> float:
        """Take a slot if the window has room (returns 0), else seconds until one frees."""
        import fcntl
        import json as _json
        with open(self._lock_path, "a+") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            try:
                now = time.time()
                try:
                    stamps = [t for t in _json.loads(self._path.read_text() or "[]") if now - t < self.WINDOW]
                except (OSError, ValueError):
                    stamps = []
                if len(stamps) < self.limit:
                    stamps.append(now)
                    self._path.write_text(_json.dumps(stamps))
                    return 0.0
                return max(0.05, self.WINDOW - (now - min(stamps)))
            finally:
                fcntl.flock(lf, fcntl.LOCK_UN)

    def used(self) -> int:
        try:
            import json as _json
            now = time.time()
            return sum(1 for t in _json.loads(self._path.read_text() or "[]") if now - t < self.WINDOW)
        except (OSError, ValueError):
            return 0

    def acquire(self, max_wait: Optional[float] = None) -> float:
        budget = self.max_wait if max_wait is None else max_wait
        start = time.monotonic()
        with self._tlock:  # one waiter per process at a time keeps ordering simple
            while True:
                need = self._try()
                waited = time.monotonic() - start
                if need == 0.0:
                    self.stats["acquired"] += 1
                    if waited > 0.001:
                        self.stats["waited"] += 1
                        self.stats["wait_ms_total"] += waited * 1000
                    return waited
                if waited + need > budget:
                    self.stats["rejected"] += 1
                    _record(self.name, ok=False)
                    raise RateLimited(f"{self.name}: {self.limit} calls/min cap reached")
                time.sleep(min(need, 1.0))

    async def acquire_async(self, max_wait: Optional[float] = None) -> float:
        import asyncio
        return await asyncio.to_thread(self.acquire, max_wait)

    @contextmanager
    def slot(self, max_wait: Optional[float] = None):
        waited = self.acquire(max_wait)
        if waited > 0.001:
            _record(self.name, ok=True, waited_ms=round(waited * 1000, 1))
        yield

    def describe(self) -> Dict[str, object]:
        used = self.used()
        return {"name": self.name, "per_minute": self.limit, "burst": 0, "available": self.limit - used,
                "max_wait_sec": self.max_wait, "shared_across_processes": True, **self.stats}


def _record(name: str, ok: bool, **attrs) -> None:
    """Hook for metrics; kept as a no-op so the limiter has no dependencies."""
    return None


# provider -> (env prefix, default per minute, default burst, default max wait)
_DEFAULTS = {
    "gemini": ("LLM_RATE_LIMIT", 10, 0, 20),
    "http": ("HTTP_RATE_LIMIT", 60, 10, 10),
}
# Hard ceiling for Gemini calls per rolling minute (free tier allows 15).
GEMINI_MAX_RPM = 10
# LLM quotas: hard shared window, never a burst.
_SHARED = {"gemini"}
_BUCKETS: Dict[str, object] = {}
_BUCKETS_LOCK = threading.Lock()


def limiter(provider: str):
    with _BUCKETS_LOCK:
        if provider not in _BUCKETS:
            prefix, rpm, burst, wait = _DEFAULTS.get(provider, ("HTTP_RATE_LIMIT", 60, 10, 10))
            if provider in _SHARED:
                # Never above GEMINI_MAX_RPM, whatever the environment says.
                rpm = max(1, min(_num(f"{prefix}_RPM", rpm), GEMINI_MAX_RPM))
                _BUCKETS[provider] = SharedWindowLimiter(provider, rpm, _num(f"{prefix}_MAX_WAIT_SEC", wait))
                return _BUCKETS[provider]
            _BUCKETS[provider] = TokenBucket(
                provider, _num(f"{prefix}_RPM", rpm), _num(f"{prefix}_BURST", burst), _num(f"{prefix}_MAX_WAIT_SEC", wait))
        return _BUCKETS[provider]


def all_limiters() -> Dict[str, Dict[str, object]]:
    for p in _DEFAULTS:
        limiter(p)
    with _BUCKETS_LOCK:
        buckets = list(_BUCKETS.values())
    return {b.name: b.describe() for b in buckets}


def reset() -> None:
    """Forget all buckets (tests change the env between cases)."""
    with _BUCKETS_LOCK:
        _BUCKETS.clear()

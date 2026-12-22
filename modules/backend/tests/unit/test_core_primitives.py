"""Unit tests: cursors, backoff, token bucket, cache, event streams."""
import asyncio
import random
from datetime import datetime, timezone

import pytest

from modules.backend.src.core import cache as cache_mod
from modules.backend.src.core import event_bus
from modules.backend.src.core.errors import AppError
from modules.backend.src.core.pagination import decode_cursor, encode_cursor
from modules.backend.src.core.ratelimit import TokenBucket
from modules.backend.src.workers.render_queue import backoff_delay


# --- cursors -----------------------------------------------------------------

def test_cursor_round_trips_and_is_opaque():
    ts = datetime(2026, 12, 22, 10, 0, 0, 123456, tzinfo=timezone.utc).isoformat()
    cursor = encode_cursor({"t": ts, "i": 41231})
    assert "{" not in cursor and "=" not in cursor  # url-safe, no padding
    assert decode_cursor(cursor, ("t", "i")) == {"t": ts, "i": 41231}


@pytest.mark.parametrize("bad", ["not-base64!!", encode_cursor({"t": "x"}), encode_cursor(["list"])])
def test_bad_cursor_is_a_400_not_a_500(bad):
    with pytest.raises(AppError) as exc:
        decode_cursor(bad, ("t", "i"))
    assert exc.value.status_code == 400 and exc.value.code == "INVALID_CURSOR"


# --- backoff -----------------------------------------------------------------

def test_backoff_grows_exponentially_within_jitter_bounds_and_caps():
    rng = random.Random(7)
    for attempt, ceiling in [(1, 2), (2, 4), (3, 8), (4, 16), (10, 60)]:
        for _ in range(50):
            d = backoff_delay(attempt, base=2, cap=60, rng=rng)
            assert ceiling / 2 <= d <= ceiling, (attempt, d)


def test_backoff_jitter_spreads_simultaneous_retries():
    rng = random.Random(1)
    delays = {round(backoff_delay(3, base=2, cap=60, rng=rng), 3) for _ in range(20)}
    assert len(delays) > 15  # not a thundering herd


# --- token bucket ------------------------------------------------------------

def test_local_bucket_allows_burst_then_limits_with_retry_after():
    bucket = TokenBucket("t", capacity=3, refill_per_sec=0.5)
    assert [bucket.take("u1")[0] for _ in range(3)] == [True, True, True]
    allowed, retry = bucket.take("u1")
    assert not allowed and 0 < retry <= 2.0
    assert bucket.take("u2")[0]  # per-user isolation


def test_redis_bucket_is_atomic_lua_and_shared(fake_redis):
    a = TokenBucket("llm-test", capacity=2, refill_per_sec=0.01)
    b = TokenBucket("llm-test", capacity=2, refill_per_sec=0.01)  # "another replica"
    assert a.take("u")[0] and b.take("u")[0]
    allowed, retry = a.take("u")
    assert not allowed and retry > 1


def test_bucket_falls_back_to_local_when_redis_errors(monkeypatch):
    from modules.backend.src.core import ratelimit

    class Broken:
        def eval(self, *a, **k):
            raise ConnectionError("redis down")

    monkeypatch.setattr(ratelimit, "get_redis", lambda: Broken())
    bucket = TokenBucket("t2", capacity=1, refill_per_sec=0.001)
    assert bucket.take("u")[0] is True
    assert bucket.take("u")[0] is False


# --- cache ---------------------------------------------------------------

def test_local_cache_hit_miss_ttl_and_versioning():
    c = cache_mod.Cache("unit", ttl_sec=60)
    key = c.key("a", c.version("doc:1"), "q")
    assert c.get(key) is None
    c.set(key, {"x": 1})
    assert c.get(key) == {"x": 1}
    c.bump_version("doc:1")
    assert c.get(c.key("a", c.version("doc:1"), "q")) is None  # old generation unreachable


def test_single_flight_computes_once_under_concurrency():
    import threading
    import time

    c = cache_mod.Cache("sf", ttl_sec=60)
    calls = []

    def compute():
        calls.append(1)
        time.sleep(0.2)
        return {"v": 42}

    results = []
    threads = [threading.Thread(target=lambda: results.append(c.get_or_compute(c.key("hot"), compute)))
               for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results == [{"v": 42}] * 8
    assert len(calls) == 1


def test_redis_cache_shares_entries(fake_redis):
    c1, c2 = cache_mod.Cache("shared"), cache_mod.Cache("shared")
    c1.set(c1.key("k"), [1, 2])
    assert c2.get(c2.key("k")) == [1, 2]


def test_cache_bypasses_a_broken_redis(monkeypatch):
    from modules.backend.src.core import metrics

    class Broken:
        def get(self, *_a, **_k):
            raise ConnectionError("down")

        set = delete = incr = get

    monkeypatch.setattr(cache_mod, "get_redis", lambda: Broken())
    c = cache_mod.Cache("broken")
    before = metrics.CACHE_ERRORS.labels("broken")._value.get()
    assert c.get(c.key("k")) is None  # miss, not an exception
    c.set(c.key("k"), 1)  # swallowed
    assert c.get_or_compute(c.key("k2"), lambda: {"fresh": True}) == {"fresh": True}
    assert metrics.CACHE_ERRORS.labels("broken")._value.get() > before


def test_stable_hash_normalises_whitespace_and_case():
    assert cache_mod.stable_hash("What is  Backprop?") == cache_mod.stable_hash("what is backprop?")


# --- event streams -----------------------------------------------------------

def _bus_contract(bus):
    topic = "lesson:t1"
    ids = [bus.publish(topic, "e", {"n": i}) for i in range(5)]
    assert all(event_bus.parse_id(a) < event_bus.parse_id(b) for a, b in zip(ids, ids[1:]))
    after_two = bus.range_after(topic, ids[1])
    assert [e.data["n"] for e in after_two] == [2, 3, 4]
    assert bus.last_id(topic) == ids[-1]
    assert bus.oldest_id(topic) == ids[0]
    assert bus.range_after(topic, ids[-1]) == []

    async def waiter():
        task = asyncio.ensure_future(bus.wait(topic, ids[-1], timeout=2.0))
        await asyncio.sleep(0.05)
        bus.publish(topic, "late", {"n": 5})
        return await task

    got = asyncio.run(waiter())
    assert [e.type for e in got] == ["late"]


def test_memory_bus_contract():
    _bus_contract(event_bus.MemoryStreamBus(maxlen=100))


def test_redis_stream_bus_contract(fake_redis):
    _bus_contract(event_bus.RedisStreamBus(fake_redis, maxlen=100))


def test_memory_bus_trims_to_maxlen():
    bus = event_bus.MemoryStreamBus(maxlen=3)
    ids = [bus.publish("t", "e", {"n": i}) for i in range(10)]
    assert bus.oldest_id("t") == ids[-3]


def test_ids_compare_numerically_not_lexically():
    assert event_bus.parse_id("999-0") < event_bus.parse_id("1000-0")
    assert event_bus.parse_id("1000-2") < event_bus.parse_id("1000-10")

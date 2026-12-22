"""Per-lesson event streams with replay ("resume from last event id").

Why streams and not Pub/Sub: Pub/Sub is fire-and-forget, so a client that is
reconnecting when an event is published never sees it. A stream keeps the
last ``MAXLEN`` events with monotonically increasing ids, so a client sends
the last id it saw and the server replays exactly the gap, then goes live.

Backends
--------
* ``RedisStreamBus``: ``XADD stream MAXLEN ~ N`` / ``XRANGE`` / ``XREAD BLOCK``.
  Shared by every API replica, so a socket on replica B sees events that
  were produced on replica A.
* ``MemoryStreamBus``: same semantics inside one process (dev, tests, a
  single free-tier box). Ids use the Redis ``<ms>-<seq>`` format so clients
  can't tell the difference.

Event ids compare as (ms, seq) tuples; never compare them as strings.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Optional

from modules.backend.src.config import settings
from modules.backend.src.core.redis_client import get_redis, trip

logger = logging.getLogger(__name__)

STREAM_PREFIX = "shikshak:stream:"


def topic_for_lesson(lesson_id: str) -> str:
    return f"lesson:{lesson_id}"


def parse_id(event_id: str) -> tuple[int, int]:
    try:
        ms, _, seq = str(event_id).partition("-")
        return int(ms), int(seq or 0)
    except ValueError:
        return (0, 0)


@dataclass
class StreamEvent:
    id: str
    type: str
    data: dict = field(default_factory=dict)

    def as_message(self) -> dict:
        return {"id": self.id, "type": self.type, "data": self.data}


class MemoryStreamBus:
    """Bounded in-process streams with blocking reads for async consumers."""

    name = "memory"

    def __init__(self, maxlen: int = 1000) -> None:
        self._streams: dict[str, deque[StreamEvent]] = {}
        self._last: dict[str, tuple[int, int]] = {}
        self._lock = threading.Lock()
        self._maxlen = maxlen
        self._waiters: dict[str, list[tuple[asyncio.AbstractEventLoop, asyncio.Event]]] = {}

    def _next_id(self, topic: str) -> str:
        ms = int(time.time() * 1000)
        last_ms, last_seq = self._last.get(topic, (0, -1))
        seq = last_seq + 1 if ms <= last_ms else 0
        ms = max(ms, last_ms)
        self._last[topic] = (ms, seq)
        return f"{ms}-{seq}"

    def publish(self, topic: str, event_type: str, data: dict) -> str:
        with self._lock:
            stream = self._streams.setdefault(topic, deque(maxlen=self._maxlen))
            event = StreamEvent(self._next_id(topic), event_type, data)
            stream.append(event)
            waiters = list(self._waiters.get(topic, []))
        for loop, ev in waiters:
            try:
                loop.call_soon_threadsafe(ev.set)
            except RuntimeError:
                pass  # loop closed
        return event.id

    def range_after(self, topic: str, after_id: Optional[str], count: int = 500) -> list[StreamEvent]:
        with self._lock:
            stream = list(self._streams.get(topic, ()))
        if after_id in (None, "", "$"):
            return [] if after_id == "$" else stream[-count:]
        floor = parse_id(after_id)
        return [e for e in stream if parse_id(e.id) > floor][:count]

    def oldest_id(self, topic: str) -> Optional[str]:
        with self._lock:
            stream = self._streams.get(topic)
            return stream[0].id if stream else None

    def last_id(self, topic: str) -> Optional[str]:
        with self._lock:
            stream = self._streams.get(topic)
            return stream[-1].id if stream else None

    async def wait(self, topic: str, after_id: Optional[str], timeout: float) -> list[StreamEvent]:
        """Events strictly after ``after_id`` ("0-0" = from the start), waiting
        up to ``timeout`` seconds for the first one."""
        after = after_id or "0-0"
        events = self.range_after(topic, after)
        if events:
            return events
        loop = asyncio.get_running_loop()
        ev = asyncio.Event()
        with self._lock:
            self._waiters.setdefault(topic, []).append((loop, ev))
        try:
            events = self.range_after(topic, after)  # close the publish race
            if events:
                return events
            try:
                await asyncio.wait_for(ev.wait(), timeout)
            except asyncio.TimeoutError:
                return []
            return self.range_after(topic, after)
        finally:
            with self._lock:
                lst = self._waiters.get(topic, [])
                if (loop, ev) in lst:
                    lst.remove((loop, ev))

    def reset(self) -> None:
        with self._lock:
            self._streams.clear()
            self._last.clear()


class RedisStreamBus:
    """Redis Streams backend (shared across replicas)."""

    name = "redis"

    def __init__(self, client: Any, maxlen: int = 1000) -> None:
        self.client = client
        self._maxlen = maxlen

    @staticmethod
    def _key(topic: str) -> str:
        return STREAM_PREFIX + topic

    @staticmethod
    def _decode(entry: tuple) -> StreamEvent:
        raw_id, fields = entry
        eid = raw_id.decode() if isinstance(raw_id, bytes) else str(raw_id)
        get = lambda k: fields.get(k) if k in fields else fields.get(k.encode())  # noqa: E731
        etype = get("type")
        etype = etype.decode() if isinstance(etype, bytes) else (etype or "event")
        raw = get("data")
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        return StreamEvent(eid, etype, data)

    def publish(self, topic: str, event_type: str, data: dict) -> str:
        eid = self.client.xadd(
            self._key(topic),
            {"type": event_type, "data": json.dumps(data, default=str)},
            maxlen=self._maxlen,
            approximate=True,
        )
        return eid.decode() if isinstance(eid, bytes) else str(eid)

    def range_after(self, topic: str, after_id: Optional[str], count: int = 500) -> list[StreamEvent]:
        if after_id == "$":
            return []
        if not after_id:
            rows = self.client.xrevrange(self._key(topic), count=count)
            return [self._decode(r) for r in reversed(rows)]
        rows = self.client.xrange(self._key(topic), min=f"({after_id}", max="+", count=count)
        return [self._decode(r) for r in rows]

    def oldest_id(self, topic: str) -> Optional[str]:
        rows = self.client.xrange(self._key(topic), count=1)
        return self._decode(rows[0]).id if rows else None

    def last_id(self, topic: str) -> Optional[str]:
        rows = self.client.xrevrange(self._key(topic), count=1)
        return self._decode(rows[0]).id if rows else None

    async def wait(self, topic: str, after_id: Optional[str], timeout: float) -> list[StreamEvent]:
        start = after_id or "0-0"
        block_ms = max(1, int(timeout * 1000))
        loop = asyncio.get_running_loop()
        # XREAD BLOCK is a blocking socket call: run it off the event loop.
        rows = await loop.run_in_executor(
            None, lambda: self.client.xread({self._key(topic): start}, count=500, block=block_ms)
        )
        events: list[StreamEvent] = []
        for _stream, entries in rows or []:
            events.extend(self._decode(e) for e in entries)
        return events


_memory_bus = MemoryStreamBus(maxlen=settings.event_stream_maxlen)


def get_bus():
    """Redis Streams when Redis is configured and up, else the local bus."""
    client = get_redis()
    if client is not None:
        return RedisStreamBus(client, maxlen=settings.event_stream_maxlen)
    return _memory_bus


def publish(topic: str, event_type: str, data: dict) -> Optional[str]:
    """Best-effort publish for *ephemeral* events (render progress ticks).

    Durable state transitions go through the outbox instead.
    """
    bus = get_bus()
    try:
        return bus.publish(topic, event_type, data)
    except Exception:
        logger.warning("Event publish failed on %s; falling back to local bus", bus.name, exc_info=True)
        trip()
        return _memory_bus.publish(topic, event_type, data)


def memory_bus() -> MemoryStreamBus:
    return _memory_bus

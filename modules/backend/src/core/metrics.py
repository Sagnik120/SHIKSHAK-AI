"""Prometheus metrics (served at /metrics).

Route *templates* (``/api/v1/lessons/{lesson_id}``) are used as labels, never
raw paths, so cardinality stays bounded no matter how many ids exist.
If ``prometheus_client`` is not installed every metric is a silent no-op.
"""
from __future__ import annotations

import time
from typing import Any

try:  # pragma: no cover - exercised implicitly
    from prometheus_client import (
        CONTENT_TYPE_LATEST,
        CollectorRegistry,
        Counter,
        Gauge,
        Histogram,
        generate_latest,
    )

    _ENABLED = True
except ImportError:  # pragma: no cover
    _ENABLED = False


class _Noop:
    def labels(self, *_a: Any, **_k: Any) -> "_Noop":
        return self

    def inc(self, *_a: Any, **_k: Any) -> None: ...
    def dec(self, *_a: Any, **_k: Any) -> None: ...
    def set(self, *_a: Any, **_k: Any) -> None: ...
    def observe(self, *_a: Any, **_k: Any) -> None: ...


if _ENABLED:
    REGISTRY = CollectorRegistry(auto_describe=True)
    LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)

    HTTP_REQUESTS = Counter(
        "http_requests_total", "HTTP requests", ["method", "route", "status"], registry=REGISTRY
    )
    HTTP_LATENCY = Histogram(
        "http_request_duration_seconds", "HTTP request latency", ["method", "route"],
        buckets=LATENCY_BUCKETS, registry=REGISTRY,
    )
    HTTP_IN_FLIGHT = Gauge("http_requests_in_flight", "In-flight HTTP requests", registry=REGISTRY)
    CACHE_HITS = Counter("cache_hits_total", "Cache hits", ["cache"], registry=REGISTRY)
    CACHE_MISSES = Counter("cache_misses_total", "Cache misses", ["cache"], registry=REGISTRY)
    CACHE_ERRORS = Counter("cache_errors_total", "Cache backend errors (bypassed)", ["cache"], registry=REGISTRY)
    RENDER_JOBS = Counter("render_jobs_total", "Render job outcomes", ["outcome"], registry=REGISTRY)
    RENDER_STAGE_SECONDS = Histogram(
        "render_stage_duration_seconds", "Render stage duration", ["stage"],
        buckets=(0.1, 0.5, 1, 2, 5, 10, 20, 40, 80, 160), registry=REGISTRY,
    )
    RENDER_QUEUE_WAIT = Histogram(
        "render_queue_wait_seconds", "Time a job waited before a worker claimed it",
        buckets=(0.01, 0.05, 0.1, 0.5, 1, 2, 5, 10, 30, 60), registry=REGISTRY,
    )
    WS_CONNECTIONS = Gauge("ws_connections", "Open event WebSockets", registry=REGISTRY)
    WS_EVENTS_SENT = Counter("ws_events_sent_total", "Events delivered over WebSocket", ["mode"], registry=REGISTRY)
    OUTBOX_RELAYED = Counter("outbox_relayed_total", "Outbox rows published to the event stream", registry=REGISTRY)
    OUTBOX_LAG = Gauge("outbox_unpublished", "Outbox rows waiting to be relayed", registry=REGISTRY)
    IDEMPOTENT_REPLAYS = Counter("idempotency_replays_total", "Requests answered from a stored idempotent response",
                                 registry=REGISTRY)
    RATE_LIMITED = Counter("rate_limited_total", "Requests rejected by a rate limiter", ["scope"], registry=REGISTRY)
else:  # pragma: no cover
    REGISTRY = None
    CONTENT_TYPE_LATEST = "text/plain"
    HTTP_REQUESTS = HTTP_LATENCY = HTTP_IN_FLIGHT = CACHE_HITS = CACHE_MISSES = CACHE_ERRORS = _Noop()
    RENDER_JOBS = RENDER_STAGE_SECONDS = RENDER_QUEUE_WAIT = WS_CONNECTIONS = WS_EVENTS_SENT = _Noop()
    OUTBOX_RELAYED = OUTBOX_LAG = IDEMPOTENT_REPLAYS = RATE_LIMITED = _Noop()


def metrics_payload() -> tuple[bytes, str]:
    if not _ENABLED:
        return b"# prometheus_client not installed\n", "text/plain"
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST


def route_template(request: Any) -> str:
    """``/api/v1/lessons/abc`` -> ``/api/v1/lessons/{lesson_id}``.

    Included routers are mounted, so ``scope["route"].path`` is relative to
    the mount; rebuilding the template from the path and the matched
    path_params works at any nesting depth. Unrouted paths (404 scans) all
    collapse into one label so they can't explode cardinality.
    """
    scope = request.scope
    if scope.get("route") is None:
        return "unmatched"
    params = scope.get("path_params") or {}
    if not params:
        return scope.get("path", "unmatched")
    by_value = {str(v): k for k, v in params.items()}
    parts = [f"{{{by_value[seg]}}}" if seg in by_value else seg for seg in scope.get("path", "").split("/")]
    return "/".join(parts)


class Timer:
    def __init__(self) -> None:
        self.start = time.perf_counter()

    @property
    def elapsed(self) -> float:
        return time.perf_counter() - self.start

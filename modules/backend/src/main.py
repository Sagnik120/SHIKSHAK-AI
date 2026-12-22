"""Shikshak AI backend: FastAPI app, routers, static frontend, and startup wiring."""
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from modules.backend.src.api.account_routes import router as account_router
from modules.backend.src.api.admin_routes import router as admin_router
from modules.backend.src.api.auth_routes import router as auth_router
from modules.backend.src.api.dashboard_routes import router as dashboard_router
from modules.backend.src.api.lesson_routes import router as lesson_router
from modules.backend.src.api.events_ws import router as events_ws_router
from modules.backend.src.api.render_routes import admin_router as render_admin_router
from modules.backend.src.api.render_routes import router as render_router
from modules.backend.src.api.ws import router as ws_router
from modules.backend.src.config import settings
from modules.backend.src.core import metrics
from modules.backend.src.core.errors import install_error_handlers
from modules.backend.src.core.request_context import (
    REQUEST_ID_HEADER,
    RequestIdLogFilter,
    accept_or_generate,
    request_id_var,
)
from modules.backend.src.db.base import init_db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s [%(request_id)s] %(name)s: %(message)s",
)
for _handler in logging.getLogger().handlers:
    _handler.addFilter(RequestIdLogFilter())
logger = logging.getLogger(__name__)

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend" / "src"

# The grading model is warmed once per process, never once per app start-up.
_GRADER_WARMED = False

@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Startup: schema + seed, event-loop watchdog, outbox relay, render
    workers. Shutdown: stop them so leases lapse cleanly."""
    on_startup()
    await _start_watchdog()
    await _start_background_workers()
    try:
        yield
    finally:
        await _stop_background_workers()


app = FastAPI(
    lifespan=lifespan,
    title=settings.app_name,
    description="Adaptive AI teacher — accounts, lessons, live classroom, and progress tracking.",
    version="2.0.0",
    docs_url="/api/docs",
    redoc_url=None,
    openapi_url="/api/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    # e.g. ^https://shikshak-ai(-[a-z0-9-]+)?\.vercel\.app$ so Vercel preview
    # deployments (random subdomains) can reach the backend too.
    allow_origin_regex=os.getenv("CORS_ORIGIN_REGEX") or None,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key", REQUEST_ID_HEADER],
    expose_headers=[REQUEST_ID_HEADER, "Retry-After", "Idempotent-Replayed"],
)


_CHAOS_RATE = float(os.getenv("CHAOS_DROP_RESPONSE_RATE", "0") or 0)
if _CHAOS_RATE and settings.environment == "production":
    raise RuntimeError("CHAOS_DROP_RESPONSE_RATE must never be set in production")


if _CHAOS_RATE:

    @app.middleware("http")
    async def chaos_drop_responses(request: Request, call_next):
        """Benchmark B5 only: after a POST has been fully processed (and
        committed), throw its response away and return 503, exactly like a
        proxy timeout or a dropped connection. Clients then retry; only an
        idempotent API avoids duplicate work."""
        import random

        response = await call_next(request)
        if request.method == "POST" and "/renders" in request.url.path and random.random() < _CHAOS_RATE:
            return JSONResponse(status_code=503, content={"detail": "chaos: response dropped"})
        return response

    logger.warning("CHAOS MODE: dropping %.0f%% of POST /renders responses", _CHAOS_RATE * 100)


@app.middleware("http")
async def request_id_and_metrics(request: Request, call_next):
    """Correlation id for logs/errors/traces + RED metrics per route template."""
    rid = accept_or_generate(request.headers.get(REQUEST_ID_HEADER))
    token = request_id_var.set(rid)
    timer = metrics.Timer()
    metrics.HTTP_IN_FLIGHT.inc()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers[REQUEST_ID_HEADER] = rid
        return response
    finally:
        metrics.HTTP_IN_FLIGHT.dec()
        route = metrics.route_template(request)
        if route != "/metrics":
            metrics.HTTP_REQUESTS.labels(request.method, route, str(status_code)).inc()
            metrics.HTTP_LATENCY.labels(request.method, route).observe(timer.elapsed)
        request_id_var.reset(token)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    if not request.url.path.startswith(settings.api_v1_str):
        # Pages and scripts must be re-checked on every load (a cheap 304 when
        # unchanged). Without this, browsers heuristically cached old files, so
        # after an update a new page could run against an OLD shared script —
        # the module import failed and the page stayed blank.
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


install_error_handlers(app)


async def _event_loop_watchdog() -> None:
    """Warn when the event loop stalls. A stall longer than the WebSocket
    keepalive timeout silently drops every live classroom."""
    import asyncio
    import time

    while True:
        started = time.monotonic()
        await asyncio.sleep(1.0)
        lag = time.monotonic() - started - 1.0
        if lag > 2.0:
            logger.warning("Event loop stalled for %.1fs — live classrooms may disconnect", lag)


async def _start_watchdog() -> None:
    import asyncio

    app.state.loop_watchdog = asyncio.create_task(_event_loop_watchdog())


async def _start_background_workers() -> None:
    """Outbox relay + (single-box deploys) the render worker pool."""
    import asyncio

    from modules.backend.src.core import outbox

    if settings.outbox_relay_inprocess:
        app.state.relay_stop = asyncio.Event()
        app.state.relay_task = asyncio.create_task(outbox.relay_forever(app.state.relay_stop))
    if settings.render_queue_mode == "durable" and settings.render_worker_inprocess:
        from modules.backend.src.workers.render_worker import build_pool

        app.state.render_pool = build_pool().start()


async def _stop_background_workers() -> None:
    stop = getattr(app.state, "relay_stop", None)
    if stop is not None:
        stop.set()
        task = getattr(app.state, "relay_task", None)
        if task is not None:
            try:
                import asyncio

                await asyncio.wait_for(task, 2.0)
            except Exception:
                task.cancel()
    pool = getattr(app.state, "render_pool", None)
    if pool is not None:
        pool.stop()
        app.state.render_pool = None
    watchdog = getattr(app.state, "loop_watchdog", None)
    if watchdog is not None:
        watchdog.cancel()


def on_startup() -> None:
    init_db()
    from modules.backend.src.db.base import DATABASE_URL

    logger.info("Database ready (%s)", DATABASE_URL.split("@")[-1] if "@" in DATABASE_URL else DATABASE_URL)

    # Agent-decision traces are emitted by modules that must not import the
    # backend, so the persistence side is wired up here.
    from modules.backend.src.services import agent_trace_sink

    agent_trace_sink.install()
    if not settings.smtp_configured:
        logger.warning(
            "SMTP is not configured — OTP emails will be written to data/outbox/ "
            "and the code returned in the API response as 'dev_otp'. "
            "Set SMTP_USER and SMTP_PASSWORD in .env for real delivery."
        )
    # Warm the AI container so the first lesson request isn't paying import cost.
    try:
        from modules.backend.src.integrations.container import services

        logger.info("AI services ready: %s", ", ".join(sorted(services)))
    except Exception:
        logger.exception("AI service container failed to initialise")

    # The answer-grading model otherwise loads on the first answer, which
    # stalled that learner's first "Grading…" by several seconds.
    global _GRADER_WARMED
    if _GRADER_WARMED or os.getenv("WARM_GRADER", "true").lower() in ("0", "false", "no"):
        return
    _GRADER_WARMED = True

    def _warm_grader() -> None:
        try:
            from modules.ml_core.src.embeddings.embedding_client import get_similarity

            get_similarity("warm up", "warm up")
            logger.info("Answer-grading model ready")
        except Exception:
            logger.warning("Answer-grading model warm-up failed", exc_info=True)

    import threading

    threading.Thread(target=_warm_grader, name="warm-grader", daemon=True).start()


api = settings.api_v1_str
app.include_router(auth_router, prefix=api)
app.include_router(account_router, prefix=api)
app.include_router(lesson_router, prefix=api)
app.include_router(dashboard_router, prefix=api)
app.include_router(ws_router, prefix=api)
app.include_router(admin_router, prefix=api)
app.include_router(render_router, prefix=api)
app.include_router(render_admin_router, prefix=api)
app.include_router(events_ws_router, prefix=api)


@app.get("/healthz", tags=["system"])
def liveness():
    """Liveness: the process is up and serving. No dependencies checked, so a
    database blip never makes the orchestrator kill healthy containers."""
    return {"status": "ok"}


@app.get("/readyz", tags=["system"])
def readiness():
    """Readiness: can this replica serve traffic? The database is required.
    Redis is reported but NOT required: without it the cache is bypassed and
    events fall back to the local stream (see the failure-mode table)."""
    from sqlalchemy import text

    from modules.backend.src.core import redis_client
    from modules.backend.src.db.base import engine

    checks: dict = {}
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception:
        checks["database"] = "unavailable"
    redis_ok = redis_client.ping()
    checks["redis"] = "not_configured" if redis_ok is None else ("ok" if redis_ok else "unavailable")
    ready = checks["database"] == "ok"
    return JSONResponse(status_code=200 if ready else 503,
                        content={"status": "ready" if ready else "not_ready", "checks": checks})


@app.api_route("/metrics", methods=["GET", "HEAD"], include_in_schema=False)
def prometheus_metrics():
    body, _ = metrics.metrics_payload()
    # Classic Prometheus text format 0.0.4: accepted by every scraper, including
    # Grafana Cloud's "Metrics Endpoint" connection tester (which rejects 1.0.0).
    return Response(content=body, media_type="text/plain; version=0.0.4; charset=utf-8")


@app.get("/health", tags=["system"])
def health_check():
    from modules.backend.src.db.base import engine
    from sqlalchemy import text

    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False

    return {
        "status": "ok" if db_ok else "degraded",
        "database": "ok" if db_ok else "unavailable",
        "email": "smtp" if settings.smtp_configured else "dev-outbox",
        "environment": settings.environment,
        "version": app.version,
    }


# --- Static frontend ------------------------------------------------------
# Mounted last so it never shadows an API route.
# SERVE_LEGACY_UI=false (set by run.py) leaves this port API-only, so the
# Next.js app on port 3000 is the only website.
_SERVE_LEGACY_UI = os.getenv("SERVE_LEGACY_UI", "true").strip().lower() not in ("0", "false", "no", "off")

if not _SERVE_LEGACY_UI:
    logger.info("Legacy static frontend disabled (SERVE_LEGACY_UI=false); serving the API only")
elif FRONTEND_DIR.exists():

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(FRONTEND_DIR / "index.html")

    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
else:
    logger.warning("Frontend directory not found at %s", FRONTEND_DIR)

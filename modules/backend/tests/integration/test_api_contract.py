"""API contract: one error envelope, request ids, probes, metrics, rate limits, cookies."""
import pytest

API = "/api/v1"


def _assert_envelope(resp, status, code=None):
    assert resp.status_code == status, resp.text
    body = resp.json()
    err = body["error"]
    assert set(err) == {"code", "message", "request_id", "details"}
    assert err["request_id"] == resp.headers["X-Request-ID"]
    assert body["detail"] == err["message"]  # back-compat field for older clients
    if code:
        assert err["code"] == code
    return err


def test_404_uses_the_error_envelope(client, auth_headers):
    resp = client.get(f"{API}/lessons/does-not-exist", headers=auth_headers)
    _assert_envelope(resp, 404, "NOT_FOUND")


def test_401_uses_the_error_envelope(client):
    _assert_envelope(client.get(f"{API}/auth/me"), 401, "UNAUTHENTICATED")


def test_422_lists_every_invalid_field(client, auth_headers):
    resp = client.post(f"{API}/lessons", json={"topic": "x", "level": "wizard", "time_budget_min": 1},
                       headers=auth_headers)
    err = _assert_envelope(resp, 422, "VALIDATION_ERROR")
    locs = {".".join(f["loc"]) for f in err["details"]["fields"]}
    assert {"body.level", "body.time_budget_min"} <= locs


def test_unhandled_exception_is_a_500_envelope_without_internals(client, auth_headers, monkeypatch):
    from fastapi.testclient import TestClient

    from modules.backend.src.main import app
    from modules.backend.src.services import lesson_service

    def boom(*_a, **_k):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(lesson_service, "dashboard_summary", boom)
    with TestClient(app, raise_server_exceptions=False) as c:
        resp = c.get(f"{API}/dashboard", headers=auth_headers)
    err = _assert_envelope(resp, 500, "INTERNAL_ERROR")
    assert "secret" not in resp.text


def test_request_id_is_generated_or_propagated(client):
    generated = client.get("/healthz")
    assert len(generated.headers["X-Request-ID"]) >= 16
    echoed = client.get("/healthz", headers={"X-Request-ID": "trace-abc-123456"})
    assert echoed.headers["X-Request-ID"] == "trace-abc-123456"
    # Log-injection attempts are replaced, not echoed.
    evil = client.get("/healthz", headers={"X-Request-ID": "bad id\nINJECT"})
    assert evil.headers["X-Request-ID"] != "bad id\nINJECT"


def test_liveness_and_readiness(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    ready = client.get("/readyz")
    assert ready.status_code == 200
    assert ready.json()["checks"] == {"database": "ok", "redis": "not_configured"}


def test_readiness_reports_redis_but_stays_ready_when_it_is_down(client, monkeypatch):
    from modules.backend.src.core import redis_client

    monkeypatch.setattr(redis_client, "ping", lambda: False)
    ready = client.get("/readyz")
    assert ready.status_code == 200  # Redis is an accelerator, not a dependency
    assert ready.json()["checks"]["redis"] == "unavailable"


def test_readiness_fails_without_the_database(client, monkeypatch):
    from modules.backend.src.db import base

    class DeadEngine:
        def connect(self):
            raise OSError("connection refused")

    monkeypatch.setattr(base, "engine", DeadEngine())
    resp = client.get("/readyz")
    assert resp.status_code == 503 and resp.json()["checks"]["database"] == "unavailable"


def test_metrics_use_route_templates_not_raw_ids(client, auth_headers):
    client.get(f"{API}/lessons/abc123", headers=auth_headers)
    text = client.get("/metrics").text
    assert "http_request_duration_seconds_bucket" in text
    assert 'route="/api/v1/lessons/{lesson_id}"' in text
    assert "abc123" not in text


def test_llm_endpoints_are_token_bucket_limited(client, auth_headers, monkeypatch):
    from modules.backend.src.core import ratelimit

    monkeypatch.setattr(ratelimit, "llm_bucket", ratelimit.TokenBucket("llm", capacity=2, refill_per_sec=0.01))
    lesson = client.post(f"{API}/lessons", json={"topic": "Backpropagation"}, headers=auth_headers).json()
    url = f"{API}/lessons/{lesson['lesson_id']}/plan"
    for _ in range(2):
        assert client.post(url, headers=auth_headers).status_code != 429
    limited = client.post(url, headers=auth_headers)
    err = _assert_envelope(limited, 429, "RATE_LIMITED")
    assert int(limited.headers["Retry-After"]) >= 1
    assert err["details"]["retry_after_sec"] >= 1


def test_login_sets_an_httponly_refresh_cookie_that_can_refresh(client, signup_payload, verified_user):
    login = client.post(f"{API}/auth/login",
                        json={"email": signup_payload["email"], "password": signup_payload["password"]})
    assert login.status_code == 200
    cookie = login.headers["set-cookie"]
    assert "shikshak_refresh=" in cookie and "HttpOnly" in cookie and "Path=/api/v1/auth" in cookie

    # Browser flow: no body, the cookie alone rotates the session.
    rotated = client.post(f"{API}/auth/refresh")
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["access_token"]

    out = client.post(f"{API}/auth/logout")
    assert out.status_code == 200
    client.cookies.clear()
    _assert_envelope(client.post(f"{API}/auth/refresh"), 401)


def test_openapi_documents_the_new_contract(client):
    spec = client.get("/api/openapi.json").json()
    paths = spec["paths"]
    assert "/api/v1/lessons/{lesson_id}/events" in paths
    assert "/api/v1/lessons/{lesson_id}/nodes/{node_id}/renders" in paths
    assert "/api/v1/admin/renders/{job_id}/requeue" in paths
    assert "202" in paths["/api/v1/lessons/{lesson_id}/nodes/{node_id}/renders"]["post"]["responses"]


@pytest.mark.parametrize("path", ["/healthz", "/readyz", "/metrics"])
def test_probes_need_no_auth(client, path):
    assert client.get(path).status_code == 200


def test_lifespan_starts_and_stops_the_inprocess_render_pool(monkeypatch):
    """Single-box deploys render in-process: the pool must start with the app
    and be fully stopped (threads joined) on shutdown."""
    from fastapi.testclient import TestClient

    from modules.backend.src.config import settings
    from modules.backend.src.main import app

    monkeypatch.setattr(settings, "render_worker_inprocess", True)
    with TestClient(app):
        pool = app.state.render_pool
        assert pool is not None
        threads = list(getattr(pool, "_threads", []))
        assert threads and all(t.is_alive() for t in threads)
    assert app.state.render_pool is None
    assert not any(t.is_alive() for t in threads)

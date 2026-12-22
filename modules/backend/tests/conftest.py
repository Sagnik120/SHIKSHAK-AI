"""Test fixtures: an isolated SQLite database per test, plus a signed-in client."""
import os
import tempfile
from pathlib import Path

import pytest

# Point every setting at a throwaway location BEFORE the app imports settings.
_TMP = Path(tempfile.mkdtemp(prefix="shikshak_test_"))
# TEST_DATABASE_URL=postgresql://... runs the whole suite against PostgreSQL
# (CI service container, or scripts/run_tests_postgres.py with embedded PG).
os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL") or f"sqlite:///{_TMP / 'test.db'}"
os.environ["SECRET_KEY"] = "test-secret-key-not-used-in-production"
os.environ["MEDIA_ROOT"] = str(_TMP / "media")
os.environ["UPLOAD_ROOT"] = str(_TMP / "uploads")
os.environ["EMAIL_DEV_FALLBACK"] = "true"
os.environ["EXPOSE_DEV_OTP"] = "true"
os.environ["SMTP_USER"] = ""
os.environ["SMTP_PASSWORD"] = ""
os.environ["OTP_RESEND_COOLDOWN_SEC"] = "0"
os.environ["SEED_DEFAULT_USERS"] = "false"
# Guardrails load an embedding model and call an LLM judge: off for the
# existing suites, on (with stub models) in the guardrail tests.
os.environ.setdefault("GUARDRAILS_ENABLED", "false")
os.environ.setdefault("RAG_TRANSLATE_QUERIES", "off")
os.environ["WARM_GRADER"] = "false"  # the app starts per test; no background model loads
# Never reach a paid / quota'd LLM from tests, whatever the developer's shell has.
os.environ["GEMINI_API_KEY"] = ""
os.environ["GOOGLE_API_KEY"] = ""
# Existing suites make many plan/practice calls; the token bucket has its own tests.
os.environ.setdefault("LLM_RATE_CAPACITY", "100000")
os.environ.setdefault("LLM_RATE_REFILL_PER_MIN", "100000")
# Redis is injected per test (fakeredis) where needed; default = in-process fallbacks.
os.environ.setdefault("REDIS_URL", "")
# A worker pool per TestClient can outlive its test and claim the next test's
# jobs. Tests that need the in-process pool opt in explicitly.
os.environ["RENDER_WORKER_INPROCESS"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from modules.backend.src.db.base import Base, SessionLocal, engine, init_db  # noqa: E402
from modules.backend.src.main import app  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_database():
    """Recreate every table so tests never observe each other's rows."""
    from modules.backend.src.core import cache, event_bus, redis_client
    from modules.backend.src.core.ratelimit import llm_bucket

    Base.metadata.drop_all(bind=engine)
    init_db()
    cache.clear_local()
    event_bus.memory_bus().reset()
    llm_bucket.reset()
    redis_client.set_client_override(None)
    yield
    redis_client.set_client_override(None)
    Base.metadata.drop_all(bind=engine)


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def db():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


DEFAULT_PASSWORD = "Shikshak2026"


@pytest.fixture
def signup_payload():
    return {
        "full_name": "Test Learner",
        "email": "learner@example.com",
        "password": DEFAULT_PASSWORD,
        "grade": "Class 10",
        "board": "CBSE",
    }


@pytest.fixture
def verified_user(client, signup_payload):
    """Register and verify an account, returning its tokens and profile."""
    signup = client.post("/api/v1/auth/signup", json=signup_payload)
    assert signup.status_code == 201, signup.text
    code = signup.json()["dev_otp"]
    assert code, "dev_otp must be exposed while SMTP is unconfigured"

    verified = client.post(
        "/api/v1/auth/verify-email",
        json={"email": signup_payload["email"], "code": code},
    )
    assert verified.status_code == 200, verified.text
    return verified.json()


@pytest.fixture
def auth_headers(verified_user):
    return {"Authorization": f"Bearer {verified_user['access_token']}"}


# ---------------------------------------------------------------------------
# Fixtures for the production-plumbing suites (cache, streams, jobs, paging)
# ---------------------------------------------------------------------------

@pytest.fixture
def fake_redis():
    """A fakeredis server injected as the app's Redis (Lua + Streams supported)."""
    fakeredis = pytest.importorskip("fakeredis")
    from modules.backend.src.core import redis_client

    server = fakeredis.FakeServer()
    client = fakeredis.FakeRedis(server=server)
    redis_client.set_client_override(client)
    yield client
    redis_client.set_client_override(None)


@pytest.fixture
def no_inprocess_workers(monkeypatch):
    """Tests that drive the render queue by hand must not race the app's pool."""
    from modules.backend.src.config import settings

    monkeypatch.setattr(settings, "render_worker_inprocess", False)
    yield


@pytest.fixture
def query_counter():
    """Counts SQL statements executed inside the `with counter:` block."""
    from sqlalchemy import event

    class Counter:
        def __init__(self):
            self.count = 0
            self.statements = []
            self.active = False

        def _hook(self, _conn, _cursor, statement, *_a):
            if self.active:
                self.count += 1
                self.statements.append(statement)

        def __enter__(self):
            self.count, self.statements, self.active = 0, [], True
            return self

        def __exit__(self, *_exc):
            self.active = False

    counter = Counter()
    event.listen(engine, "before_cursor_execute", counter._hook)
    yield counter
    event.remove(engine, "before_cursor_execute", counter._hook)


@pytest.fixture
def me(client, auth_headers):
    return client.get("/api/v1/auth/me", headers=auth_headers).json()


@pytest.fixture
def make_lesson(db):
    """Insert a lesson (with nodes) directly, bypassing the LLM planner."""
    from modules.backend.src.db.models import Lesson, LessonNodeRow

    def _make(user_id: str, title: str = "Gradient descent", nodes: int = 3, script: bool = True,
              status: str = "in_progress") -> Lesson:
        lesson = Lesson(user_id=user_id, title=title, source="topic", topic=title, status=status,
                        plan_json={"nodes": nodes})
        db.add(lesson)
        db.flush()
        for i in range(nodes):
            db.add(LessonNodeRow(
                lesson_id=lesson.id, node_id=f"n{i}", position=i, concept=f"Concept {i}",
                status="mastered" if i == 0 else "pending",
                script_text=f"Let us learn concept {i}." if script else None,
                visual_json={"type": "diagram", "content": f"Concept {i}"},
            ))
        db.commit()
        return lesson

    return _make


VALID_SEGMENT = {
    "node_id": "n0",
    "script_text": "Gradient descent walks downhill on the loss surface.",
    "language": "en",
    "visual_spec": {"type": "diagram", "content": "loss surface"},
    "avatar_cue": "neutral",
}


class FakeRunner:
    """Stand-in for the TTS -> avatar -> FFmpeg pipeline (fast, deterministic)."""

    def __init__(self, tmp_path, fail_tts_times: int = 0, avatar_error: bool = False,
                 compose_error: bool = False, tts_delay: float = 0.0):
        self.tmp = tmp_path
        self.fail_tts_times = fail_tts_times
        self.avatar_error = avatar_error
        self.compose_error = compose_error
        self.tts_delay = tts_delay
        self.calls = {"tts": 0, "visuals": 0, "avatar": 0, "compose": 0}
        self.slides_only_calls = 0

    def _file(self, name: str, data: bytes = b"x") -> str:
        path = self.tmp / name
        path.write_bytes(data)
        return str(path)

    def tts(self, segment):
        import time as _t

        self.calls["tts"] += 1
        if self.tts_delay:
            _t.sleep(self.tts_delay)
        if self.calls["tts"] <= self.fail_tts_times:
            raise ConnectionError("TTS service unreachable")
        return {"audio_path": self._file(f"a{self.calls['tts']}.mp3"), "duration_sec": 2.0,
                "word_timestamps": [], "vtt_path": self._file("c.vtt", b"WEBVTT\n"), "engine_used": "fake"}

    def visuals(self, segment):
        self.calls["visuals"] += 1
        return {"image_path": self._file("v.png"), "visual_type": "diagram"}

    def avatar(self, segment, audio_path):
        self.calls["avatar"] += 1
        if self.avatar_error:
            raise RuntimeError("avatar model OOM")
        return {"frames_dir": str(self.tmp), "frame_count": 48, "duration_sec": 2.0}

    def compose(self, node_id, tts, avatar, visual, slides_only):
        self.calls["compose"] += 1
        if slides_only:
            self.slides_only_calls += 1
        if self.compose_error:
            raise RuntimeError("ffmpeg exited 1")
        return {"node_id": node_id, "video_url": self._file(f"out{self.calls['compose']}.mp4", b"MP4"),
                "duration_sec": 2.0, "captions_vtt_url": tts.get("vtt_path")}


@pytest.fixture
def fake_runner(tmp_path):
    return FakeRunner(tmp_path)


@pytest.fixture
def segment():
    return dict(VALID_SEGMENT)


@pytest.fixture
def make_runner(tmp_path):
    return lambda **kw: FakeRunner(tmp_path, **kw)

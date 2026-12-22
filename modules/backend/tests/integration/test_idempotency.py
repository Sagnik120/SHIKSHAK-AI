"""Idempotency-Key semantics on the render and practice endpoints."""
import threading
from datetime import datetime, timedelta, timezone

import pytest

from modules.backend.src.db.base import SessionLocal
from modules.backend.src.db.models import IdempotencyKey, RenderJob

API = "/api/v1"
pytestmark = pytest.mark.usefixtures("no_inprocess_workers")


def _url(lesson_id, node="n1"):
    return f"{API}/lessons/{lesson_id}/nodes/{node}/renders"


def _jobs():
    with SessionLocal() as db:
        return db.query(RenderJob).count()


def test_render_request_returns_202_with_a_job_handle(client, auth_headers, me, make_lesson):
    lesson = make_lesson(me["id"])
    resp = client.post(_url(lesson.id), headers={**auth_headers, "Idempotency-Key": "k1"})
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["status"] == "queued" and body["status_url"] == f"{API}/renders/{body['job_id']}"
    status = client.get(body["status_url"], headers=auth_headers).json()
    assert status["status"] == "queued" and status["node_id"] == "n1"


def test_retry_with_the_same_key_returns_the_same_job(client, auth_headers, me, make_lesson):
    lesson = make_lesson(me["id"])
    headers = {**auth_headers, "Idempotency-Key": "same"}
    first = client.post(_url(lesson.id), headers=headers)
    second = client.post(_url(lesson.id), headers=headers)
    assert first.json() == second.json()
    assert second.headers.get("Idempotent-Replayed") == "true"
    assert _jobs() == 1


def test_same_key_with_a_different_body_is_rejected(client, auth_headers, me, make_lesson):
    lesson = make_lesson(me["id"])
    headers = {**auth_headers, "Idempotency-Key": "reused"}
    client.post(_url(lesson.id), headers=headers, json={"avatar_cue": "neutral"})
    resp = client.post(_url(lesson.id), headers=headers, json={"avatar_cue": "emphasis"})
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert _jobs() == 1


def test_render_requests_require_a_key(client, auth_headers, me, make_lesson):
    lesson = make_lesson(me["id"])
    resp = client.post(_url(lesson.id), headers=auth_headers)
    assert resp.status_code == 400 and "Idempotency-Key" in resp.json()["error"]["message"]


def test_keys_are_scoped_per_user(client, auth_headers, me, make_lesson, db):
    from modules.backend.src.db.models import User
    from modules.backend.src.security import create_access_token

    other = User(email="b@example.com", password_hash="x", full_name="B", is_verified=True)
    db.add(other)
    db.commit()
    mine, theirs = make_lesson(me["id"]), make_lesson(other.id)
    other_headers = {"Authorization": f"Bearer {create_access_token(other.id, other.email)}"}
    a = client.post(_url(mine.id), headers={**auth_headers, "Idempotency-Key": "shared-key"})
    b = client.post(_url(theirs.id), headers={**other_headers, "Idempotency-Key": "shared-key"})
    assert a.status_code == b.status_code == 202 and a.json()["job_id"] != b.json()["job_id"]


def test_4xx_outcomes_are_stored_but_5xx_release_the_key(client, auth_headers, me, make_lesson, monkeypatch):
    lesson = make_lesson(me["id"], script=False)
    headers = {**auth_headers, "Idempotency-Key": "k-409"}
    assert client.post(_url(lesson.id), headers=headers).status_code == 409
    replay = client.post(_url(lesson.id), headers=headers)
    assert replay.status_code == 409 and replay.headers.get("Idempotent-Replayed") == "true"

    # A server error must NOT be stored: the client's retry has to really retry.
    from fastapi.testclient import TestClient

    from modules.backend.src.main import app
    from modules.backend.src.workers import render_queue

    lesson2 = make_lesson(me["id"])
    calls = {"n": 0}
    real = render_queue.enqueue

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("db hiccup")
        return real(*a, **k)

    monkeypatch.setattr(render_queue, "enqueue", flaky)
    h2 = {**auth_headers, "Idempotency-Key": "k-500"}
    with TestClient(app, raise_server_exceptions=False) as c:
        assert c.post(_url(lesson2.id), headers=h2).status_code == 500
        assert c.post(_url(lesson2.id), headers=h2).status_code == 202


def test_fifty_parallel_identical_posts_create_exactly_one_job(client, auth_headers, me, make_lesson):
    lesson = make_lesson(me["id"])
    headers = {**auth_headers, "Idempotency-Key": "burst"}
    statuses, lock = [], threading.Lock()
    barrier = threading.Barrier(50)

    def fire():
        barrier.wait()
        r = client.post(_url(lesson.id), headers=headers)
        with lock:
            statuses.append((r.status_code, r.json().get("job_id") or r.json().get("error", {}).get("code")))

    threads = [threading.Thread(target=fire) for _ in range(50)]
    [t.start() for t in threads]
    [t.join() for t in threads]

    assert _jobs() == 1
    winners = {job for code, job in statuses if code == 202}
    assert len(winners) == 1  # every 202 names the same job
    assert all(code in (202, 409) for code, _ in statuses)  # losers: replay or "in progress"


def test_a_crash_between_job_creation_and_storing_the_response_never_duplicates(
        client, auth_headers, me, make_lesson):
    """Interview Q: the first request created the job, then the process died
    before saving the idempotent response. The retry must find that job."""
    lesson = make_lesson(me["id"])
    headers = {**auth_headers, "Idempotency-Key": "crashy"}
    first = client.post(_url(lesson.id), headers=headers).json()

    # Simulate the crash: the key row is stuck "in_progress" and old enough to be stale.
    with SessionLocal() as db:
        row = db.get(IdempotencyKey, (me["id"], "crashy"))
        row.status, row.response_body, row.response_code = "in_progress", None, None
        row.created_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        db.commit()

    retry = client.post(_url(lesson.id), headers=headers)
    assert retry.status_code == 202
    assert retry.json()["job_id"] == first["job_id"] and retry.json()["deduplicated"] is True
    assert _jobs() == 1


def test_practice_answers_are_idempotent_with_a_key(client, auth_headers, me, make_lesson, db):
    from modules.backend.src.db.models import Interaction, PracticeAttempt

    lesson = make_lesson(me["id"])
    q = Interaction(lesson_id=lesson.id, node_id="n0", question_text="2+2?", question_type="mcq",
                    options=["3", "4"], expected_concept="4", raw_answer="3", correct=False)
    db.add(q)
    db.commit()
    url = f"{API}/lessons/{lesson.id}/practice/{q.id}"
    headers = {**auth_headers, "Idempotency-Key": "answer-1"}
    a = client.post(url, json={"answer": "4"}, headers=headers)
    b = client.post(url, json={"answer": "4"}, headers=headers)
    assert a.status_code == 200, a.text
    assert a.json() == b.json()
    assert db.query(PracticeAttempt).filter_by(lesson_id=lesson.id).count() == 1

    # Without a key the endpoint behaves exactly as before (each call counts).
    client.post(url, json={"answer": "4"}, headers=auth_headers)
    assert db.query(PracticeAttempt).filter_by(lesson_id=lesson.id).count() == 2


def test_render_status_is_owner_only(client, auth_headers, me, make_lesson, db):
    from modules.backend.src.db.models import User
    from modules.backend.src.security import create_access_token

    lesson = make_lesson(me["id"])
    job_id = client.post(_url(lesson.id), headers={**auth_headers, "Idempotency-Key": "o"}).json()["job_id"]
    stranger = User(email="s@example.com", password_hash="x", full_name="S", is_verified=True)
    db.add(stranger)
    db.commit()
    resp = client.get(f"{API}/renders/{job_id}",
                      headers={"Authorization": f"Bearer {create_access_token(stranger.id, stranger.email)}"})
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "RENDER_JOB_NOT_FOUND"


def test_admin_dlq_listing_and_requeue(client, auth_headers, me, make_lesson, db):
    from modules.backend.src.db.models import User

    lesson = make_lesson(me["id"])
    job_id = client.post(_url(lesson.id), headers={**auth_headers, "Idempotency-Key": "d"}).json()["job_id"]
    assert client.post(f"{API}/admin/renders/{job_id}/requeue", headers=auth_headers).status_code == 403

    db.get(User, me["id"]).role = "admin"
    job = db.get(RenderJob, job_id)
    job.status = "dead"
    db.commit()
    dlq = client.get(f"{API}/admin/renders?status=dead", headers=auth_headers).json()
    assert [j["job_id"] for j in dlq] == [job_id]
    requeued = client.post(f"{API}/admin/renders/{job_id}/requeue", headers=auth_headers)
    assert requeued.status_code == 202 and requeued.json()["status"] == "queued"
    again = client.post(f"{API}/admin/renders/{job_id}/requeue", headers=auth_headers)
    assert again.status_code == 409

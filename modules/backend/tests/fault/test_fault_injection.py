"""Fault injection: kill a worker mid-job, take Redis down, drop sockets mid-burst."""
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from modules.backend.src.db.base import SessionLocal
from modules.backend.src.db.models import RenderJob
from modules.backend.src.workers import render_queue as rq

API = "/api/v1"
ROOT = Path(__file__).resolve().parents[4]
pytestmark = pytest.mark.usefixtures("no_inprocess_workers")


def test_sigkilled_worker_mid_render_job_is_retried_not_duplicated(segment, fake_runner):
    with SessionLocal() as db:
        job = rq.enqueue(db, node_id="n0", segment=segment)
        db.commit()
        job_id = job.id

    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).with_name("doomed_worker.py")), "2"],
        cwd=ROOT, env=dict(os.environ), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    lines = []
    deadline = time.time() + 60
    while time.time() < deadline:
        line = proc.stdout.readline()
        lines.append(line)
        if line.startswith("STARTED"):
            break
    assert any(f"CLAIMED {job_id}" in line for line in lines), "".join(lines)

    with SessionLocal() as db:
        running = db.get(RenderJob, job_id)
        assert running.status == "running" and running.lease_owner == "doomed"
    proc.send_signal(signal.SIGKILL)  # no cleanup, no lease release: a real crash
    proc.wait(10)

    assert rq.claim("survivor") is None  # lease still valid right after the crash
    reclaimed = None
    deadline = time.time() + 10
    while reclaimed is None and time.time() < deadline:
        time.sleep(0.25)
        reclaimed = rq.claim("survivor")
    assert reclaimed == job_id, "lease never expired"
    assert rq.execute(job_id, "survivor", fake_runner) == "succeeded"

    with SessionLocal() as db:
        done = db.get(RenderJob, job_id)
        assert done.status == "succeeded" and done.attempts == 2
        assert db.query(RenderJob).count() == 1  # retried, not duplicated
    assert fake_runner.calls["compose"] == 1


@pytest.fixture
def redis_down():
    """A real redis-py client pointed at a closed port: every call fails fast."""
    pytest.importorskip("redis")
    from modules.backend.src.core import redis_client

    dead = redis_client.build_client("redis://127.0.0.1:1/0")  # nothing listens on port 1
    redis_client.set_client_override(dead)
    yield dead
    redis_client.set_client_override(None)


def test_api_degrades_but_keeps_serving_when_redis_is_down(client, auth_headers, me, make_lesson, redis_down):
    from modules.backend.src.core import metrics

    lesson = make_lesson(me["id"])
    assert client.get(f"{API}/lessons", headers=auth_headers).status_code == 200
    assert client.get(f"{API}/lessons/{lesson.id}/events", headers=auth_headers).status_code == 200
    # Idempotency is DB-backed, so it still holds with Redis gone.
    h = {**auth_headers, "Idempotency-Key": "no-redis"}
    a = client.post(f"{API}/lessons/{lesson.id}/nodes/n1/renders", headers=h)
    b = client.post(f"{API}/lessons/{lesson.id}/nodes/n1/renders", headers=h)
    assert a.status_code == 202 and a.json()["job_id"] == b.json()["job_id"]
    # Rate limiting falls back to the in-process bucket instead of erroring.
    assert client.post(f"{API}/lessons/{lesson.id}/plan", headers=auth_headers).status_code != 500
    ready = client.get("/readyz").json()
    assert ready["status"] == "ready" and ready["checks"]["redis"] == "unavailable"

    # The circuit breaker is open: Redis is skipped instead of timing out on
    # every request, and caching degrades to the per-replica in-process LRU.
    from modules.backend.src.core import redis_client
    from modules.backend.src.integrations.rag_cache import SharedRetrievalCache

    assert redis_client.breaker_open()
    cache = SharedRetrievalCache()
    assert cache.get("doc1", "what is attention?", 4) is None


def test_first_redis_failure_is_counted_and_opens_the_breaker(redis_down):
    from modules.backend.src.core import cache as cache_mod
    from modules.backend.src.core import metrics, redis_client

    c = cache_mod.Cache("probe")
    before = metrics.CACHE_ERRORS.labels("probe")._value.get()
    started = time.perf_counter()
    assert c.get(c.key("k")) is None  # a miss, not an exception
    for _ in range(50):
        c.get(c.key("k"))  # breaker open: these never touch the dead socket
    assert time.perf_counter() - started < 2.0
    assert metrics.CACHE_ERRORS.labels("probe")._value.get() == before + 1
    assert redis_client.breaker_open()


def test_zero_missed_events_across_repeated_forced_reconnects(client, verified_user, me, make_lesson):
    from modules.backend.src.core import event_bus

    lesson = make_lesson(me["id"])
    topic = event_bus.topic_for_lesson(lesson.id)
    token = verified_user["access_token"]
    total = 300
    published: list[str] = []

    def publisher():
        for i in range(total):
            published.append(event_bus.publish(topic, "tick", {"i": i}))
            time.sleep(0.003)

    received: list[str] = []
    last_id = None
    t = threading.Thread(target=publisher)
    t.start()
    drops = 0
    while True:
        url = f"{API}/ws/lessons/{lesson.id}/events?token={token}" + (f"&last_id={last_id}" if last_id else "&last_id=0-0")
        with client.websocket_connect(url) as ws:
            ws.receive_json()  # welcome
            for _ in range(40):  # read a slice, then drop the connection
                msg = ws.receive_json()
                if msg["type"] != "event":
                    continue
                received.append(msg["id"])
                last_id = msg["id"]
                if len(received) == total:
                    break
        drops += 1
        if len(received) >= total:
            break
    t.join()

    assert drops >= 5  # the client really was disconnected repeatedly
    assert received == published  # every event, in order, none twice

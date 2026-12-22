"""Durable render queue: state machine, retries, DLQ, degradation, leases."""
import time
from datetime import datetime, timedelta, timezone

import pytest

from modules.backend.src.db.base import SessionLocal
from modules.backend.src.db.models import OutboxEvent, RenderJob
from modules.backend.src.workers import render_queue as rq

pytestmark = pytest.mark.usefixtures("no_inprocess_workers")


def _enqueue(segment, **kw) -> str:
    with SessionLocal() as db:
        job = rq.enqueue(db, node_id=segment["node_id"], segment=segment, **kw)
        db.commit()
        return job.id


def _job(job_id) -> RenderJob:
    with SessionLocal() as db:
        return db.get(RenderJob, job_id)


def _make_due(job_id):
    """Skip the backoff wait (the delay itself is unit-tested)."""
    with SessionLocal() as db:
        db.get(RenderJob, job_id).run_after = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()


def _run(worker, runner):
    job_id = rq.claim(worker)
    if not job_id:
        with SessionLocal() as db:
            state = [(j.id[:8], j.status, j.lease_owner, j.run_after) for j in db.query(RenderJob)]
        raise AssertionError(f"nothing claimable; jobs={state}")
    return job_id, rq.execute(job_id, worker, runner)


def test_happy_path_runs_every_stage_and_records_the_video(segment, fake_runner):
    job_id = _enqueue(segment)
    assert _job(job_id).status == "queued"
    _, outcome = _run("w1", fake_runner)

    job = _job(job_id)
    assert outcome == "succeeded" and job.status == "succeeded" and job.stage == "done"
    assert job.progress_pct == 1.0 and job.attempts == 1 and not job.degraded
    assert job.lease_owner is None and job.finished_at is not None
    video = job.result["video"]["video_url"]
    assert video.endswith(f"render_jobs/{job_id}/video_{job_id}.mp4")  # deterministic per-job path
    assert fake_runner.calls == {"tts": 1, "visuals": 1, "avatar": 1, "compose": 1}


def test_transient_failure_is_retried_with_backoff_then_succeeds(segment, make_runner):
    runner = make_runner(fail_tts_times=2)
    job_id = _enqueue(segment)

    assert _run("w1", runner)[1] == "retry"
    job = _job(job_id)
    assert job.status == "queued" and job.error_code == "RENDER_FAILED"
    delay = (job.run_after - datetime.now(timezone.utc)).total_seconds()
    assert 0.5 <= delay <= 2.1  # attempt 1 -> 1..2 s with jitter
    assert rq.claim("w1") is None  # not due yet: backoff is respected

    _make_due(job_id)
    assert _run("w1", runner)[1] == "retry"
    _make_due(job_id)
    assert _run("w1", runner)[1] == "succeeded"
    assert _job(job_id).attempts == 3


def test_exhausted_retries_dead_letter_the_job_and_admin_can_requeue(segment, make_runner, db):
    runner = make_runner(compose_error=True)
    job_id = _enqueue(segment, max_attempts=2)
    assert _run("w1", runner)[1] == "retry"
    _make_due(job_id)
    assert _run("w1", runner)[1] == "dead"
    job = _job(job_id)
    assert job.status == "dead" and job.attempts == 2 and "ffmpeg" in job.error

    with SessionLocal() as s:
        rq.requeue(s, s.get(RenderJob, job_id))
        s.commit()
    runner.compose_error = False
    assert _run("w1", runner)[1] == "succeeded"


def test_completed_stages_are_not_redone_on_retry(segment, make_runner):
    """TTS succeeded, mux failed: the retry resumes at mux (stage checkpoint)."""
    runner = make_runner(compose_error=True)
    job_id = _enqueue(segment)
    _run("w1", runner)
    runner.compose_error = False
    _make_due(job_id)
    _run("w1", runner)
    assert runner.calls["tts"] == 1 and runner.calls["avatar"] == 1
    assert runner.calls["compose"] == 2


def test_avatar_failure_degrades_to_audio_and_slides_instead_of_failing(segment, make_runner):
    runner = make_runner(avatar_error=True)
    job_id = _enqueue(segment)
    assert _run("w1", runner)[1] == "degraded"
    job = _job(job_id)
    assert job.status == "succeeded" and job.degraded is True and job.attempts == 1
    assert runner.slides_only_calls == 1


def test_invalid_segment_goes_straight_to_the_dlq(segment, fake_runner):
    bad = dict(segment)
    del bad["visual_spec"]
    job_id = _enqueue(bad)
    assert _run("w1", fake_runner)[1] == "dead"
    assert _job(job_id).error_code == "INVALID_SEGMENT"


def test_a_crashed_worker_lease_expires_and_another_worker_finishes(segment, fake_runner):
    job_id = _enqueue(segment)
    assert rq.claim("doomed-worker", lease_sec=60) == job_id
    assert rq.claim("w2") is None  # leased: invisible to others

    # The worker "dies": it never heartbeats again. Fast-forward past the lease.
    with SessionLocal() as db:
        db.get(RenderJob, job_id).lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()

    assert rq.claim("w2") == job_id
    assert rq.execute(job_id, "w2", fake_runner) == "succeeded"
    job = _job(job_id)
    assert job.attempts == 2 and job.status == "succeeded"


def test_a_worker_that_lost_its_lease_cannot_overwrite_the_new_owner(segment, fake_runner):
    """Fencing: the zombie's late writes are rejected, not applied."""
    job_id = _enqueue(segment)
    rq.claim("zombie")
    with SessionLocal() as db:
        job = db.get(RenderJob, job_id)
        job.lease_owner, job.lease_expires_at = "w2", datetime.now(timezone.utc) + timedelta(minutes=5)
        db.commit()

    assert rq.execute(job_id, "zombie", fake_runner) == "lease_lost"
    assert rq.heartbeat(job_id, "zombie") is False
    assert rq.fail(job_id, "zombie", "X", "late") == "lease_lost"
    job = _job(job_id)
    assert job.lease_owner == "w2" and job.status == "running" and job.result is None


def test_concurrent_claims_hand_each_job_to_exactly_one_worker(segment):
    import threading

    ids = {_enqueue(dict(segment, node_id=f"n{i}")) for i in range(6)}
    claimed, lock = [], threading.Lock()

    def worker(name):
        while True:
            job_id = rq.claim(name)
            if job_id is None:
                return
            with lock:
                claimed.append(job_id)

    threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(claimed) == sorted(ids)  # every job once, none twice


def test_state_changes_go_through_the_outbox_and_progress_to_the_stream(segment, fake_runner, me, make_lesson):
    from modules.backend.src.core import event_bus

    lesson = make_lesson(me["id"])
    job_id = _enqueue(segment, user_id=me["id"], lesson_id=lesson.id)
    _run("w1", fake_runner)

    with SessionLocal() as db:
        kinds = [o.event_type for o in db.query(OutboxEvent).order_by(OutboxEvent.id)]
    assert kinds[0] == "render_queued" and kinds[-1] == "render_succeeded"

    progress = [e for e in event_bus.memory_bus().range_after(event_bus.topic_for_lesson(lesson.id), None)
                if e.type == "render_progress"]
    stages = [e.data["stage"] for e in progress]
    assert stages == ["tts", "avatar", "mux"] and all(e.data["job_id"] == job_id for e in progress)


def test_worker_pool_drains_the_queue(segment, make_runner):
    runner = make_runner()
    ids = [_enqueue(dict(segment, node_id=f"n{i}")) for i in range(5)]
    pool = rq.RenderWorkerPool(lambda: runner, threads=3).start()
    try:
        deadline = time.time() + 15
        while time.time() < deadline and any(_job(i).status != "succeeded" for i in ids):
            time.sleep(0.05)
    finally:
        pool.stop()
    assert all(_job(i).status == "succeeded" for i in ids)
    assert runner.calls["compose"] == 5  # no job rendered twice


def test_facade_keeps_the_live_classroom_interface(segment, fake_runner):
    """render_segment -> job id; get_status -> RenderJobStatus-shaped view."""
    facade = rq.DurableAvatarFacade(inner=object())
    job_id = facade.render_segment(segment)
    assert facade.get_status(job_id).status == "queued"
    _run("w1", fake_runner)
    status = facade.get_status(job_id)
    assert status.status == "done" and status.result.duration_sec == 2.0
    assert facade.get_status("nope") is None


def test_a_stopping_worker_hands_an_unstarted_job_back(segment):
    job_id = _enqueue(segment)
    assert rq.claim("w-stopping") == job_id
    assert rq.release(job_id, "w-stopping") is True
    job = _job(job_id)
    assert job.status == "queued" and job.lease_owner is None and job.attempts == 0
    assert rq.release(job_id, "w-stopping") is False  # fenced: no longer ours

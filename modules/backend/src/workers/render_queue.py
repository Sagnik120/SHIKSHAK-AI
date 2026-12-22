"""Durable render queue: lesson videos rendered off the request path.

State machine
-------------
    queued --claim--> running(tts) -> running(avatar) -> running(mux) --> succeeded
       ^                   |  (exception: attempts < max)
       |                   v
       +---- backoff ---- queued (run_after = now + 2^n s +/- jitter)
                           |  (exception: attempts == max)
                           v
                          dead  (dead-letter queue; admin can requeue)

* **Leases, not locks.** A claim sets ``lease_owner`` + ``lease_expires_at``
  and a heartbeat thread renews it. A worker that is killed stops renewing,
  the lease lapses, and another worker re-claims the job: at-least-once
  execution with no stuck jobs.
* **Fencing.** Every write a worker makes is ``... WHERE lease_owner = me``.
  A worker that lost its lease (GC pause, network partition) cannot
  overwrite the new owner's progress or result.
* **Stage checkpoints.** Each finished stage is saved on the job, so a retry
  resumes after the last completed stage instead of redoing TTS. Stage files
  live at ``media/render_jobs/{job_id}/{stage}.{ext}`` (the video as ``video_{job_id}.mp4``, unique so a re-explained node gets a new cache-busting URL): a retry overwrites
  them, never duplicates them.
* **Graceful degradation.** If the avatar stage fails or times out, the job
  still succeeds with a voice-over-slides video and ``degraded=true``,
  instead of failing the lesson.
* **Claiming.** PostgreSQL: ``SELECT ... FOR UPDATE SKIP LOCKED`` so N workers
  never contend on one row. SQLite (single writer): a compare-and-set UPDATE.
"""
from __future__ import annotations

import concurrent.futures
import contextvars
import logging
import os
import random
import shutil
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from modules.backend.src.config import settings
from modules.backend.src.core import event_bus, metrics, outbox
from modules.backend.src.db.base import IS_POSTGRES, SessionLocal
from modules.backend.src.db.models import RenderJob

logger = logging.getLogger(__name__)

# (user_id, lesson_id) of the live classroom that is asking for a render.
# Set by the WebSocket session; copied into executor threads with the context.
render_owner: contextvars.ContextVar[Optional[tuple[str, str]]] = contextvars.ContextVar(
    "render_owner", default=None
)

BACKOFF_BASE_SEC = float(os.getenv("RENDER_BACKOFF_BASE_SEC", "2"))
BACKOFF_CAP_SEC = float(os.getenv("RENDER_BACKOFF_CAP_SEC", "60"))
AVATAR_TIMEOUT_SEC = float(os.getenv("RENDER_AVATAR_TIMEOUT_SEC", "240"))
POLL_IDLE_SEC = float(os.getenv("RENDER_POLL_SEC", "0.25"))

TERMINAL = ("succeeded", "dead")


class LeaseLost(Exception):
    """Another worker owns this job now; stop without writing anything."""


class RetryableRenderError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def backoff_delay(attempt: int, base: float = BACKOFF_BASE_SEC, cap: float = BACKOFF_CAP_SEC,
                  rng: random.Random | None = None) -> float:
    """Exponential backoff with "equal jitter": half fixed, half random.

    attempt 1 -> 1-2 s, 2 -> 2-4 s, 3 -> 4-8 s ... capped. The jitter spreads
    retries of jobs that failed together (e.g. a TTS outage) so they don't all
    come back in the same instant.
    """
    r = rng or random
    ceiling = min(cap, base * (2 ** max(0, attempt - 1)))
    return ceiling / 2 + r.random() * ceiling / 2


def job_dir(job_id: str) -> Path:
    path = settings.media_root / "render_jobs" / job_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def _place(src: Optional[str], job_id: str, name: str) -> Optional[str]:
    """Copy a stage artifact to its deterministic per-job path (overwrite)."""
    if not src or not os.path.exists(src):
        return src
    dest = job_dir(job_id) / name
    if os.path.abspath(src) == os.path.abspath(dest):
        return str(dest)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    shutil.copyfile(src, tmp)
    os.replace(tmp, dest)  # atomic: readers see the old or the new file, never half
    return str(dest)


def _topic(job: RenderJob) -> Optional[str]:
    return event_bus.topic_for_lesson(job.lesson_id) if job.lesson_id else None


def job_view(job: RenderJob) -> dict:
    """Public JSON shape of a job (GET /renders/{id})."""
    video = (job.result or {}).get("video") or {}
    return {
        "job_id": job.id,
        "lesson_id": job.lesson_id,
        "node_id": job.node_id,
        "status": job.status,
        "stage": job.stage,
        "progress_pct": round(job.progress_pct * 100, 1),
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "degraded": job.degraded,
        "error_code": job.error_code,
        "error": job.error,
        "video_ready": job.status == "succeeded",
        "duration_sec": video.get("duration_sec"),
        "created_at": _aware(job.created_at).isoformat() if job.created_at else None,
        "started_at": _aware(job.started_at).isoformat() if job.started_at else None,
        "finished_at": _aware(job.finished_at).isoformat() if job.finished_at else None,
        "next_attempt_at": _aware(job.run_after).isoformat() if job.status == "queued" and job.attempts else None,
    }


# ---------------------------------------------------------------------------
# Producer side
# ---------------------------------------------------------------------------

def enqueue(
    db: Session,
    *,
    node_id: str,
    segment: dict,
    user_id: Optional[str] = None,
    lesson_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    max_attempts: Optional[int] = None,
) -> RenderJob:
    """Add a job in the caller's transaction (commit makes it visible to workers)."""
    job = RenderJob(
        user_id=user_id,
        lesson_id=lesson_id,
        node_id=node_id,
        status="queued",
        stage="queued",
        progress_pct=0.0,
        attempts=0,
        max_attempts=max_attempts or settings.render_max_attempts,
        run_after=_now(),
        payload={"segment": segment},
        idempotency_key=idempotency_key,
    )
    db.add(job)
    db.flush()
    if lesson_id:
        outbox.record(db, event_bus.topic_for_lesson(lesson_id), "render_queued",
                      {"job_id": job.id, "node_id": node_id})
    metrics.RENDER_JOBS.labels("queued").inc()
    return job


def find_by_idempotency_key(db: Session, user_id: str, key: str) -> Optional[RenderJob]:
    return db.scalars(
        select(RenderJob).where(RenderJob.user_id == user_id, RenderJob.idempotency_key == key)
    ).first()


def requeue(db: Session, job: RenderJob) -> RenderJob:
    """Move a dead (DLQ) job back to the queue with a fresh attempt budget."""
    job.status = "queued"
    job.stage = "queued"
    job.progress_pct = 0.0
    job.attempts = 0
    job.error = None
    job.error_code = None
    job.lease_owner = None
    job.lease_expires_at = None
    job.finished_at = None
    job.run_after = _now()
    if job.lesson_id:
        outbox.record(db, event_bus.topic_for_lesson(job.lesson_id), "render_requeued",
                      {"job_id": job.id, "node_id": job.node_id})
    db.flush()
    metrics.RENDER_JOBS.labels("requeued").inc()
    return job


# ---------------------------------------------------------------------------
# Worker side
# ---------------------------------------------------------------------------

def _claimable(now: datetime):
    return or_(
        and_(RenderJob.status == "queued", RenderJob.run_after <= now),
        # A running job whose lease lapsed: its worker died.
        and_(RenderJob.status == "running", RenderJob.lease_expires_at < now),
    )


def claim(worker_id: str, lease_sec: Optional[int] = None) -> Optional[str]:
    """Atomically take the next runnable job. Returns its id, or None."""
    lease = timedelta(seconds=lease_sec or settings.render_lease_sec)
    now = _now()
    with SessionLocal() as db:
        if IS_POSTGRES:
            job = db.scalars(
                select(RenderJob).where(_claimable(now)).order_by(RenderJob.run_after)
                .limit(1).with_for_update(skip_locked=True)
            ).first()
            if job is None:
                return None
            reclaimed = job.status == "running"
            first_claim = job.started_at is None
            job.status = "running"
            job.lease_owner = worker_id
            job.lease_expires_at = now + lease
            job.attempts += 1
            job.started_at = job.started_at or now
            if job.stage == "queued":
                job.stage = "tts"
            db.commit()
            job_id = job.id
            created = _aware(job.created_at)
        else:
            candidate = db.scalars(
                select(RenderJob).where(_claimable(now)).order_by(RenderJob.run_after).limit(1)
            ).first()
            if candidate is None:
                return None
            reclaimed = candidate.status == "running"
            first_claim = candidate.started_at is None
            # Compare-and-set: only succeeds if nobody claimed it in between.
            result = db.execute(
                update(RenderJob)
                .where(RenderJob.id == candidate.id, _claimable(now))
                .values(
                    status="running",
                    lease_owner=worker_id,
                    lease_expires_at=now + lease,
                    attempts=RenderJob.attempts + 1,
                    started_at=candidate.started_at or now,
                    stage="tts" if candidate.stage == "queued" else candidate.stage,
                )
                .execution_options(synchronize_session=False)
            )
            db.commit()
            if result.rowcount != 1:
                return None
            job_id = candidate.id
            created = _aware(candidate.created_at)
    if reclaimed:
        logger.warning("Render job %s re-claimed by %s after its lease expired", job_id, worker_id)
        metrics.RENDER_JOBS.labels("lease_expired").inc()
    if first_claim and created:
        metrics.RENDER_QUEUE_WAIT.observe(max(0.0, (now - created).total_seconds()))
    return job_id


def _fenced_update(db: Session, job_id: str, worker_id: str, **values: Any) -> None:
    result = db.execute(
        update(RenderJob)
        .where(RenderJob.id == job_id, RenderJob.lease_owner == worker_id, RenderJob.status == "running")
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        db.rollback()
        raise LeaseLost(job_id)


def release(job_id: str, worker_id: str) -> bool:
    """Hand a claimed-but-unstarted job back (graceful shutdown), without
    spending one of its attempts."""
    with SessionLocal() as db:
        try:
            _fenced_update(db, job_id, worker_id, status="queued", lease_owner=None,
                           lease_expires_at=None, attempts=RenderJob.attempts - 1)
            db.commit()
            return True
        except LeaseLost:
            return False


def heartbeat(job_id: str, worker_id: str, lease_sec: Optional[int] = None) -> bool:
    lease = timedelta(seconds=lease_sec or settings.render_lease_sec)
    with SessionLocal() as db:
        try:
            _fenced_update(db, job_id, worker_id, lease_expires_at=_now() + lease)
            db.commit()
            return True
        except LeaseLost:
            return False


def _progress(job_id: str, worker_id: str, stage: str, pct: float, lesson_id: Optional[str],
              node_id: str, extra: Optional[dict] = None, lease_sec: Optional[int] = None) -> None:
    lease = timedelta(seconds=lease_sec or settings.render_lease_sec)
    with SessionLocal() as db:
        values: dict[str, Any] = {"stage": stage, "progress_pct": pct, "lease_expires_at": _now() + lease}
        if extra is not None:
            values["result"] = extra
        _fenced_update(db, job_id, worker_id, **values)
        db.commit()
    if lesson_id:
        # Ephemeral: losing one progress tick is harmless, so no outbox here.
        event_bus.publish(event_bus.topic_for_lesson(lesson_id), "render_progress",
                          {"job_id": job_id, "node_id": node_id, "stage": stage,
                           "progress_pct": round(pct * 100, 1)})


def _finish(job_id: str, worker_id: str, video: dict, degraded: bool, stages: dict) -> None:
    now = _now()
    with SessionLocal() as db:
        _fenced_update(
            db, job_id, worker_id,
            status="succeeded", stage="done", progress_pct=1.0, degraded=degraded,
            result={"stages": stages, "video": video}, finished_at=now,
            lease_owner=None, lease_expires_at=None, error=None, error_code=None,
        )
        job = db.get(RenderJob, job_id)
        if job is not None and job.lesson_id:
            outbox.record(db, event_bus.topic_for_lesson(job.lesson_id), "render_succeeded",
                          {"job_id": job_id, "node_id": job.node_id, "degraded": degraded,
                           "duration_sec": video.get("duration_sec")})
        db.commit()
    metrics.RENDER_JOBS.labels("degraded" if degraded else "succeeded").inc()


def fail(job_id: str, worker_id: str, code: str, message: str, rng: random.Random | None = None) -> str:
    """Record a failed attempt: schedule a retry, or dead-letter the job."""
    now = _now()
    with SessionLocal() as db:
        job = db.get(RenderJob, job_id)
        if job is None or job.lease_owner != worker_id or job.status != "running":
            return "lease_lost"
        if job.attempts >= job.max_attempts:
            outcome = "dead"
            values = dict(status="dead", finished_at=now, lease_owner=None, lease_expires_at=None,
                          error_code=code, error=message[:1000])
        else:
            outcome = "retry"
            values = dict(status="queued", run_after=now + timedelta(seconds=backoff_delay(job.attempts, rng=rng)),
                          lease_owner=None, lease_expires_at=None, error_code=code, error=message[:1000])
        _fenced_update(db, job_id, worker_id, **values)
        if job.lesson_id:
            outbox.record(
                db, event_bus.topic_for_lesson(job.lesson_id),
                "render_dead" if outcome == "dead" else "render_retry_scheduled",
                {"job_id": job_id, "node_id": job.node_id, "attempt": job.attempts,
                 "error_code": code},
            )
        db.commit()
    metrics.RENDER_JOBS.labels(outcome).inc()
    return outcome


class _Heartbeat:
    """Renews the lease every lease/3 seconds while a job runs."""

    def __init__(self, job_id: str, worker_id: str, lease_sec: int) -> None:
        self.job_id, self.worker_id, self.lease_sec = job_id, worker_id, lease_sec
        self.lost = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"hb-{job_id[:8]}", daemon=True)

    def _run(self) -> None:
        interval = max(0.5, self.lease_sec / 3)
        while not self._stop.wait(interval):
            try:
                if not heartbeat(self.job_id, self.worker_id, self.lease_sec):
                    self.lost.set()
                    return
            except Exception:
                logger.warning("Lease heartbeat failed for %s", self.job_id, exc_info=True)

    def __enter__(self) -> "_Heartbeat":
        self._thread.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._stop.set()


# ---------------------------------------------------------------------------
# Pipeline execution
# ---------------------------------------------------------------------------

class PipelineRunner:
    """Adapts the AvatarVoiceService components to resumable stages."""

    def __init__(self, avatar_service: Any) -> None:
        self.svc = avatar_service

    def tts(self, segment: Any) -> dict:
        res = self.svc.tts.synthesize(text=segment.script_text, language=segment.language,
                                      avatar_cue=segment.avatar_cue)
        return res.model_dump() if hasattr(res, "model_dump") else dict(res)

    def visuals(self, segment: Any) -> dict:
        res = self.svc.visuals.render(segment.visual_spec)
        return res.model_dump() if hasattr(res, "model_dump") else dict(res)

    def avatar(self, segment: Any, audio_path: str) -> dict:
        res = self.svc.avatar.render(script_text=segment.script_text, language=segment.language,
                                     avatar_cue=segment.avatar_cue, audio_path=audio_path)
        return res.model_dump() if hasattr(res, "model_dump") else dict(res)

    def compose(self, node_id: str, tts: dict, avatar: dict, visual: dict, slides_only: bool) -> dict:
        from modules.avatar_voice.src.models import AvatarRenderResult, TTSResult, VisualRenderResult

        res = self.svc.compositor.compose(
            node_id=node_id,
            tts_result=TTSResult(**tts),
            avatar_result=AvatarRenderResult(**avatar),
            visual_result=VisualRenderResult(**visual),
            slides_only=slides_only,
        )
        return res.model_dump() if hasattr(res, "model_dump") else dict(res)


def _segment_from(payload: dict) -> Any:
    from modules.avatar_voice.src.models import TeachingSegment

    return TeachingSegment(**(payload or {}).get("segment", {}))


def execute(job_id: str, worker_id: str, runner: Any, lease_sec: Optional[int] = None) -> str:
    """Run (or resume) one claimed job. Returns the outcome."""
    lease = lease_sec or settings.render_lease_sec
    with SessionLocal() as db:
        job = db.get(RenderJob, job_id)
        if job is None:
            return "missing"
        lesson_id, node_id = job.lesson_id, job.node_id
        payload = dict(job.payload or {})
        stages: dict = dict((job.result or {}).get("stages") or {})

    try:
        segment = _segment_from(payload)
    except Exception as exc:  # malformed payload: never going to succeed
        logger.error("Render job %s has an invalid segment: %s", job_id, exc)
        with SessionLocal() as db:
            job = db.get(RenderJob, job_id)
            if job is not None:
                job.attempts = job.max_attempts
                db.commit()
        return fail(job_id, worker_id, "INVALID_SEGMENT", str(exc))

    degraded = bool(stages.get("avatar", {}).get("degraded"))
    try:
        with _Heartbeat(job_id, worker_id, lease) as hb:
            if "tts" not in stages:
                _progress(job_id, worker_id, "tts", 0.05, lesson_id, node_id, lease_sec=lease)
                t0 = time.perf_counter()
                tts = runner.tts(segment)
                tts["audio_path"] = _place(tts.get("audio_path"), job_id,
                                           "tts" + (Path(tts.get("audio_path") or "a.mp3").suffix or ".mp3"))
                if tts.get("vtt_path"):
                    tts["vtt_path"] = _place(tts["vtt_path"], job_id, "tts.vtt")
                visual = runner.visuals(segment)
                metrics.RENDER_STAGE_SECONDS.labels("tts").observe(time.perf_counter() - t0)
                stages["tts"], stages["visual"] = tts, visual
                _progress(job_id, worker_id, "avatar", 0.35, lesson_id, node_id, {"stages": stages}, lease)
            if hb.lost.is_set():
                raise LeaseLost(job_id)

            if "avatar" not in stages:
                t0 = time.perf_counter()
                try:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                        fut = pool.submit(runner.avatar, segment, stages["tts"].get("audio_path"))
                        avatar = fut.result(timeout=AVATAR_TIMEOUT_SEC)
                except Exception as exc:
                    # Degrade instead of failing the lesson: voice + slides.
                    logger.warning("Avatar stage failed for job %s (%s); degrading to audio+slides", job_id, exc)
                    degraded = True
                    avatar = {"frames_dir": "", "frame_count": 0, "fps": 24,
                              "duration_sec": float(stages["tts"].get("duration_sec") or 0.0),
                              "tier": "degraded", "tier_used": "degraded",
                              "tier_used_reason": f"avatar stage failed: {str(exc)[:200]}", "degraded": True}
                metrics.RENDER_STAGE_SECONDS.labels("avatar").observe(time.perf_counter() - t0)
                stages["avatar"] = avatar
                _progress(job_id, worker_id, "mux", 0.75, lesson_id, node_id, {"stages": stages}, lease)
            if hb.lost.is_set():
                raise LeaseLost(job_id)

            t0 = time.perf_counter()
            avatar_args = {k: v for k, v in stages["avatar"].items() if k != "degraded"}
            video = runner.compose(node_id, stages["tts"], avatar_args, stages["visual"], slides_only=degraded)
            video["video_url"] = _place(video.get("video_url"), job_id, f"video_{job_id}.mp4")
            if video.get("captions_vtt_url"):
                video["captions_vtt_url"] = stages["tts"].get("vtt_path") or video["captions_vtt_url"]
            metrics.RENDER_STAGE_SECONDS.labels("mux").observe(time.perf_counter() - t0)
            if hb.lost.is_set():
                raise LeaseLost(job_id)
            _finish(job_id, worker_id, video, degraded, stages)
            return "degraded" if degraded else "succeeded"
    except LeaseLost:
        logger.warning("Worker %s lost the lease on job %s; abandoning without writes", worker_id, job_id)
        return "lease_lost"
    except Exception as exc:
        logger.exception("Render job %s attempt failed", job_id)
        return fail(job_id, worker_id, getattr(exc, "code", "RENDER_FAILED"), f"{type(exc).__name__}: {exc}")


# ---------------------------------------------------------------------------
# Worker pool
# ---------------------------------------------------------------------------

class RenderWorkerPool:
    """N worker threads, each: claim -> execute -> repeat."""

    def __init__(self, runner_factory, threads: int = 2, name: Optional[str] = None) -> None:
        self.runner_factory = runner_factory
        self.threads = max(1, threads)
        self.base_id = name or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def _loop(self, idx: int) -> None:
        worker_id = f"{self.base_id}/{idx}"
        runner = None
        while not self._stop.is_set():
            try:
                job_id = claim(worker_id)
            except Exception:
                # e.g. tables being recreated by tests, DB briefly unreachable
                logger.debug("Render claim failed", exc_info=True)
                job_id = None
            if job_id is None:
                self._stop.wait(POLL_IDLE_SEC)
                continue
            if self._stop.is_set():
                # Stop arrived while we were claiming: give the job back now
                # instead of starting work a deploy is about to kill.
                release(job_id, worker_id)
                break
            try:
                runner = runner or self.runner_factory()
                outcome = execute(job_id, worker_id, runner)
                logger.info("Render job %s -> %s (%s)", job_id, outcome, worker_id)
            except Exception:
                logger.exception("Render worker %s crashed on job %s", worker_id, job_id)

    def start(self) -> "RenderWorkerPool":
        for i in range(self.threads):
            t = threading.Thread(target=self._loop, args=(i,), name=f"render-worker-{i}", daemon=True)
            t.start()
            self._threads.append(t)
        logger.info("Render worker pool started: %d thread(s) as %s", self.threads, self.base_id)
        return self

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout)


# ---------------------------------------------------------------------------
# Drop-in facade for the teaching loop
# ---------------------------------------------------------------------------

class _StatusView:
    """Quacks like avatar_voice.models.RenderJobStatus for the live classroom."""

    def __init__(self, job: RenderJob) -> None:
        from modules.avatar_voice.src.models import RenderedVideoSegment

        mapping = {"queued": "queued", "running": "rendering", "succeeded": "done", "dead": "failed"}
        self.job_id = job.id
        self.status = mapping.get(job.status, "queued")
        self.progress_pct = job.progress_pct
        self.stage = job.stage
        self.degraded = job.degraded
        self.error = job.error
        video = (job.result or {}).get("video")
        self.result = RenderedVideoSegment(**video) if (video and job.status == "succeeded") else None


class DurableAvatarFacade:
    """Replaces AvatarVoiceService.render_segment/get_status with the durable
    queue; everything else (tts, compositor, render_segment_sync...) is
    delegated to the wrapped service unchanged."""

    def __init__(self, inner: Any) -> None:
        object.__setattr__(self, "_inner", inner)

    def render_segment(self, segment: Any) -> str:
        data = segment.model_dump() if hasattr(segment, "model_dump") else dict(segment)
        owner = render_owner.get()
        with SessionLocal() as db:
            job = enqueue(db, node_id=data.get("node_id") or "node", segment=data,
                          user_id=owner[0] if owner else None, lesson_id=owner[1] if owner else None)
            db.commit()
            return job.id

    def get_status(self, job_id: str) -> Optional[_StatusView]:
        with SessionLocal() as db:
            job = db.get(RenderJob, job_id)
            return _StatusView(job) if job is not None else None

    def __getattr__(self, item: str) -> Any:
        return getattr(object.__getattribute__(self, "_inner"), item)

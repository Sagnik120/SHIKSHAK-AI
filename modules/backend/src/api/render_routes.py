"""Lesson-video render jobs: 202 + job id, status polling, DLQ requeue.

    POST /api/v1/lessons/{lesson_id}/nodes/{node_id}/renders   (Idempotency-Key required) -> 202
    GET  /api/v1/renders/{job_id}
    GET  /api/v1/lessons/{lesson_id}/renders
    GET  /api/v1/admin/renders?status=dead                      (dead-letter queue)
    POST /api/v1/admin/renders/{job_id}/requeue
"""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.backend.src.api.admin_routes import require_admin
from modules.backend.src.config import settings
from modules.backend.src.core.errors import AppError, ErrorCode
from modules.backend.src.core.idempotency import run_idempotent
from modules.backend.src.db.base import get_db
from modules.backend.src.db.models import Lesson, LessonNodeRow, RenderJob, User
from modules.backend.src.deps import get_current_user
from modules.backend.src.workers import render_queue

router = APIRouter(tags=["renders"])
admin_router = APIRouter(prefix="/admin", tags=["admin"])


class RenderRequest(BaseModel):
    """Optional overrides; by default the node's saved script is rendered."""

    model_config = ConfigDict(extra="forbid")
    avatar_cue: Literal["neutral", "emphasis", "questioning", "encouraging", "celebratory"] = "neutral"


class RenderAccepted(BaseModel):
    job_id: str
    status: str
    status_url: str
    events_url: str
    deduplicated: bool = False


class RenderJobOut(BaseModel):
    job_id: str
    lesson_id: Optional[str]
    node_id: str
    status: str
    stage: str
    progress_pct: float
    attempts: int
    max_attempts: int
    degraded: bool
    error_code: Optional[str]
    error: Optional[str]
    video_ready: bool
    duration_sec: Optional[float]
    created_at: Optional[str]
    started_at: Optional[str]
    finished_at: Optional[str]
    next_attempt_at: Optional[str]


def _owned_lesson(db: Session, lesson_id: str, user: User) -> Lesson:
    lesson = db.get(Lesson, lesson_id)
    if not lesson or lesson.user_id != user.id:
        raise AppError(404, ErrorCode.LESSON_NOT_FOUND, "Lesson not found.")
    return lesson


def _segment_for(lesson: Lesson, node: LessonNodeRow, cue: str) -> dict:
    visual = dict(node.visual_json or {})
    if not visual.get("type"):
        visual = {"type": node.visual_type or "diagram", "content": node.concept}
    visual.setdefault("content", node.concept)
    return {
        "node_id": node.node_id,
        "script_text": node.script_text,
        "language": lesson.language or "en",
        "visual_spec": visual,
        "avatar_cue": cue,
    }


def _accepted(job: RenderJob, deduplicated: bool = False) -> dict:
    api = settings.api_v1_str
    return RenderAccepted(
        job_id=job.id,
        status=job.status,
        status_url=f"{api}/renders/{job.id}",
        events_url=f"{api}/ws/lessons/{job.lesson_id}/events",
        deduplicated=deduplicated,
    ).model_dump()


@router.post(
    "/lessons/{lesson_id}/nodes/{node_id}/renders",
    status_code=202,
    response_model=RenderAccepted,
    responses={202: {"description": "Render accepted; poll status_url or listen on events_url"}},
)
def request_render(
    lesson_id: str,
    node_id: str,
    request: Request,
    body: Optional[RenderRequest] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
):
    """Queue a video render for a concept and return immediately (202).

    Requires an ``Idempotency-Key`` header: a retried request (double click,
    flaky network) returns the same job instead of rendering twice.
    """
    body = body or RenderRequest()

    def handler():
        lesson = _owned_lesson(db, lesson_id, user)
        key = request.headers.get("Idempotency-Key")
        existing = render_queue.find_by_idempotency_key(db, user.id, key) if key else None
        if existing is not None:
            return 202, _accepted(existing, deduplicated=True)
        node = db.scalars(
            select(LessonNodeRow).where(LessonNodeRow.lesson_id == lesson.id, LessonNodeRow.node_id == node_id)
        ).first()
        if node is None:
            raise AppError(404, ErrorCode.NOT_FOUND, "That concept is not part of this lesson.")
        if not (node.script_text or "").strip():
            raise AppError(409, ErrorCode.CONFLICT, "This concept has not been explained yet, so there is no script to render.")
        job = render_queue.enqueue(
            db, node_id=node.node_id, segment=_segment_for(lesson, node, body.avatar_cue),
            user_id=user.id, lesson_id=lesson.id, idempotency_key=key,
        )
        db.commit()  # the stored idempotent response must describe committed work
        return 202, _accepted(job)

    return run_idempotent(request, db, user.id, body.model_dump(), handler, required=True)


@router.get("/renders/{job_id}", response_model=RenderJobOut)
def render_status(job_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db, scope="function")):
    job = db.get(RenderJob, job_id)
    if job is None or (job.user_id != user.id and user.role != "admin"):
        raise AppError(404, ErrorCode.RENDER_JOB_NOT_FOUND, "Render job not found.")
    return render_queue.job_view(job)


@router.get("/lessons/{lesson_id}/renders", response_model=list[RenderJobOut])
def lesson_renders(lesson_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db, scope="function")):
    lesson = _owned_lesson(db, lesson_id, user)
    jobs = db.scalars(
        select(RenderJob).where(RenderJob.lesson_id == lesson.id).order_by(RenderJob.created_at.desc()).limit(50)
    ).all()
    return [render_queue.job_view(j) for j in jobs]


@admin_router.get("/renders", response_model=list[RenderJobOut])
def admin_renders(
    status: Literal["queued", "running", "succeeded", "dead"] = Query(default="dead"),
    limit: int = Query(default=50, ge=1, le=200),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """Ops view. ``status=dead`` is the dead-letter queue; queued/running use
    the partial index ix_render_jobs_active."""
    jobs = db.scalars(
        select(RenderJob).where(RenderJob.status == status).order_by(RenderJob.created_at.desc()).limit(limit)
    ).all()
    return [render_queue.job_view(j) for j in jobs]


@admin_router.post("/renders/{job_id}/requeue", status_code=202, response_model=RenderJobOut)
def admin_requeue(job_id: str, _: User = Depends(require_admin), db: Session = Depends(get_db, scope="function")):
    job = db.get(RenderJob, job_id)
    if job is None:
        raise AppError(404, ErrorCode.RENDER_JOB_NOT_FOUND, "Render job not found.")
    if job.status != "dead":
        raise AppError(409, ErrorCode.CONFLICT, f"Only dead-lettered jobs can be requeued (this one is {job.status}).")
    render_queue.requeue(db, job)
    db.commit()
    return render_queue.job_view(job)


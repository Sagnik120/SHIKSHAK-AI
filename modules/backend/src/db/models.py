"""SQLAlchemy ORM models backing accounts, lessons, and progress tracking."""
import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from modules.backend.src.db.base import Base, UTCDateTime


# JSONB on PostgreSQL (binary, indexable), plain JSON text on SQLite.
JSONType = JSON().with_variant(JSONB(), "postgresql")


def _uuid() -> str:
    return uuid.uuid4().hex


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, onupdate=utcnow, nullable=False
    )


# --------------------------------------------------------------------------
# Accounts & authentication
# --------------------------------------------------------------------------

class User(Base, TimestampMixin):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)

    is_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    role: Mapped[str] = mapped_column(String(20), default="student", nullable=False)

    # Learner preferences (drive lesson defaults)
    preferred_language: Mapped[str] = mapped_column(String(10), default="en", nullable=False)
    preferred_level: Mapped[str] = mapped_column(String(20), default="beginner", nullable=False)
    # Learning goal on the AI skill map: a concept id, "__all__" or "__track_<id>".
    skill_goal_id: Mapped[Optional[str]] = mapped_column(String(80))
    # Placement check result: {"known": [concept ids], "difficulty": 1-5, "at": iso}.
    placement_json: Mapped[Optional[dict]] = mapped_column(JSONType)
    # Spaced review: {concept_id: {"interval": days, "last": iso, "due": iso, "lapsed": iso|None,
    #                 "pending": [question dicts] | None, "answers": {qid: bool}}}
    review_json: Mapped[Optional[dict]] = mapped_column(JSONType)
    preferred_style: Mapped[Optional[str]] = mapped_column(String(40), default="visual")
    default_time_budget_min: Mapped[int] = mapped_column(Integer, default=15, nullable=False)

    grade: Mapped[Optional[str]] = mapped_column(String(40))
    board: Mapped[Optional[str]] = mapped_column(String(40))
    avatar_color: Mapped[str] = mapped_column(String(7), default="#2A3FA0", nullable=False)
    # An uploaded photo (file under UPLOAD_ROOT/avatars) or a picked illustrated avatar.
    avatar_path: Mapped[Optional[str]] = mapped_column(String(300))
    avatar_choice: Mapped[Optional[str]] = mapped_column(String(40))

    # Security posture
    failed_login_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_until: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    last_login_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    password_changed_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    # Bumped on every password change. Embedded in access tokens so older ones
    # are rejected immediately, without depending on second-granular clocks.
    token_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    # One predefined mentor per student (parent/guardian/tutor), notified by
    # email on a HUMAN escalation. A join table would be over-engineering for
    # a 1:1 relationship with no mentor-side login of its own.
    mentor_name: Mapped[Optional[str]] = mapped_column(String(120))
    mentor_email: Mapped[Optional[str]] = mapped_column(String(320))

    lessons: Mapped[list["Lesson"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    documents: Mapped[list["Document"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    refresh_tokens: Mapped[list["RefreshToken"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    otps: Mapped[list["OTPCode"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    profile: Mapped[Optional["LearnerProfileRow"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", uselist=False
    )

    @property
    def initials(self) -> str:
        parts = [p for p in self.full_name.split() if p]
        if not parts:
            return self.email[:2].upper()
        if len(parts) == 1:
            return parts[0][:2].upper()
        return (parts[0][0] + parts[-1][0]).upper()


class OTPCode(Base):
    """Single-use, hashed, expiring one-time codes for email verification and reset."""

    __tablename__ = "otp_codes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    purpose: Mapped[str] = mapped_column(String(30), nullable=False)  # verify_email | reset_password
    code_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    consumed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)

    user: Mapped["User"] = relationship(back_populates="otps")

    __table_args__ = (Index("ix_otp_user_purpose", "user_id", "purpose"),)


class RefreshToken(Base):
    """Rotating refresh tokens; stores only a SHA-256 digest of the token."""

    __tablename__ = "refresh_tokens"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    user_agent: Mapped[Optional[str]] = mapped_column(String(300))
    ip_address: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)

    user: Mapped["User"] = relationship(back_populates="refresh_tokens")


class RateLimitEntry(Base):
    """Persistent sliding-window counters for auth endpoint throttling."""

    __tablename__ = "rate_limits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bucket: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False, index=True)


# --------------------------------------------------------------------------
# Documents & lessons
# --------------------------------------------------------------------------

class Document(Base, TimestampMixin):
    __tablename__ = "documents"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    filename: Mapped[str] = mapped_column(String(300), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(120), nullable=False)
    file_path: Mapped[str] = mapped_column(String(600), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="ingesting", nullable=False)
    error: Mapped[Optional[str]] = mapped_column(Text)
    source_lang: Mapped[Optional[str]] = mapped_column(String(10))
    chunk_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    chapters: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    key_terms: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)

    user: Mapped["User"] = relationship(back_populates="documents")


class Lesson(Base, TimestampMixin):
    """One teaching session: plan, live state, and final outcome."""

    __tablename__ = "lessons"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Token used to authorise the live WebSocket for this lesson.
    session_token_hash: Mapped[Optional[str]] = mapped_column(String(64), index=True)

    title: Mapped[str] = mapped_column(String(300), nullable=False)
    source: Mapped[str] = mapped_column(String(20), default="topic", nullable=False)  # topic|document
    topic: Mapped[Optional[str]] = mapped_column(Text)
    document_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), index=True
    )
    # Set when the lesson was started from the AI skill map: the concept it
    # teaches and the learner's goal. Both optional; plain lessons leave them null.
    skill_concept_id: Mapped[Optional[str]] = mapped_column(String(80))
    skill_goal_id: Mapped[Optional[str]] = mapped_column(String(80))
    # Live difficulty (1-5) and how it moved: {"streak": n, "log": [{from,to,reason,at}]}.
    # Null on lessons created before the feature; set on the first graded answer.
    difficulty: Mapped[Optional[int]] = mapped_column(Integer)
    difficulty_state: Mapped[Optional[dict]] = mapped_column(JSONType)
    # Practice Lab: fresh questions generated for the weakest concepts.
    # {"items": [{id, node_id, concept, question_text, type, options, expected_concept, difficulty}], "at": iso}
    practice_extra: Mapped[Optional[dict]] = mapped_column(JSONType)

    level: Mapped[str] = mapped_column(String(20), default="beginner", nullable=False)
    language: Mapped[str] = mapped_column(String(10), default="en", nullable=False)
    time_budget_min: Mapped[int] = mapped_column(Integer, default=15, nullable=False)
    style: Mapped[Optional[str]] = mapped_column(String(40))

    plan_lesson_id: Mapped[Optional[str]] = mapped_column(String(120))
    plan_json: Mapped[Optional[dict]] = mapped_column(JSONType)

    status: Mapped[str] = mapped_column(String(20), default="created", nullable=False)
    # created | planned | in_progress | completed | escalated (paused for a mentor) | abandoned
    fsm_state: Mapped[str] = mapped_column(String(30), default="CREATED", nullable=False)
    current_node_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    started_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    completed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    total_watch_sec: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # Wrong answers before this moment no longer count toward escalation
    # (set when the learner continues after a pause, or relearns a concept).
    history_reset_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    # "Learn this again" on a skipped concept: where to go back to afterwards.
    # {"node_id", "return_index", "return_status", "return_fsm"}
    resume_point: Mapped[Optional[dict]] = mapped_column(JSONType)

    user: Mapped["User"] = relationship(back_populates="lessons")
    document: Mapped[Optional["Document"]] = relationship(lazy="joined")
    nodes: Mapped[list["LessonNodeRow"]] = relationship(
        back_populates="lesson", cascade="all, delete-orphan", order_by="LessonNodeRow.position"
    )
    interactions: Mapped[list["Interaction"]] = relationship(
        back_populates="lesson", cascade="all, delete-orphan"
    )
    report: Mapped[Optional["ReportRow"]] = relationship(
        back_populates="lesson", cascade="all, delete-orphan", uselist=False
    )
    events: Mapped[list["LessonEvent"]] = relationship(
        back_populates="lesson", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_lesson_user_status", "user_id", "status"),
        # The lesson list is ordered by recency per user.
        Index("ix_lesson_user_updated", "user_id", "updated_at"),
    )


class LessonNodeRow(Base, TimestampMixin):
    """Per-concept progress within a lesson — the unit we track mastery on."""

    __tablename__ = "lesson_nodes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    lesson_id: Mapped[str] = mapped_column(
        ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False, index=True
    )
    node_id: Mapped[str] = mapped_column(String(80), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)

    concept: Mapped[str] = mapped_column(Text, nullable=False)
    depth: Mapped[str] = mapped_column(String(20), default="core", nullable=False)
    est_minutes: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    visual_type: Mapped[str] = mapped_column(String(30), default="diagram", nullable=False)
    checkpoint_question: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    # pending | teaching | questioning | mastered | struggling | skipped | completed (watched, no checkpoint)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    mastery_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    times_reexplained: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    script_text: Mapped[Optional[str]] = mapped_column(Text)
    video_url: Mapped[Optional[str]] = mapped_column(String(600))
    video_path: Mapped[Optional[str]] = mapped_column(String(600))
    captions_url: Mapped[Optional[str]] = mapped_column(String(600))
    duration_sec: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    citation_json: Mapped[Optional[dict]] = mapped_column(JSONType)
    # {"key_points": [...], "example": "..."} as returned by the Explainer, so
    # the notes survive a reload and can be downloaded after the lesson.
    notes_json: Mapped[Optional[dict]] = mapped_column(JSONType)
    # The segment's visual spec, so a reconnect can re-render the SAME script
    # without asking the LLM for a new one.
    visual_json: Mapped[Optional[dict]] = mapped_column(JSONType)
    # Mid-video questions for the current video: {"issued_at": iso,
    # "items": [{"index", "word", "at_sec", "question": {InteractionEvent}}]}
    checkpoints_json: Mapped[Optional[dict]] = mapped_column(JSONType)
    # How the concept was finished beyond its status: "after help" (mastered
    # after a mentor pause), "needs review" (skipped), "after review" (mastered
    # on a later relearn).
    review_note: Mapped[Optional[str]] = mapped_column(String(40))

    first_seen_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    completed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)

    lesson: Mapped["Lesson"] = relationship(back_populates="nodes")

    __table_args__ = (UniqueConstraint("lesson_id", "node_id", name="uq_lesson_node"),)


class Interaction(Base):
    """A checkpoint question, the learner's answer, and how it was graded."""

    __tablename__ = "interactions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    lesson_id: Mapped[str] = mapped_column(
        ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False, index=True
    )
    node_id: Mapped[str] = mapped_column(String(80), nullable=False, index=True)

    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    question_type: Mapped[str] = mapped_column(String(40), nullable=False)
    options: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    expected_concept: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # Which mid-video checkpoint of the node's current video this question is.
    checkpoint_index: Mapped[Optional[int]] = mapped_column(Integer)

    raw_answer: Mapped[Optional[str]] = mapped_column(Text)
    response_time_sec: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)

    correct: Mapped[Optional[bool]] = mapped_column(Boolean)
    partial_credit: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    misconception_tag: Mapped[Optional[str]] = mapped_column(String(120), index=True)
    feedback_text: Mapped[Optional[str]] = mapped_column(Text)
    adaptation_action: Mapped[Optional[str]] = mapped_column(String(20))
    adaptation_reason: Mapped[Optional[str]] = mapped_column(Text)

    asked_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    answered_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)

    lesson: Mapped["Lesson"] = relationship(back_populates="interactions")

    __table_args__ = (
        # failure_count / latest_interaction / pending_interaction all filter
        # on (lesson_id, node_id) and sort by asked_at.
        Index("ix_interactions_lesson_node_asked", "lesson_id", "node_id", "asked_at"),
    )


class ReportRow(Base):
    __tablename__ = "reports"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    lesson_id: Mapped[str] = mapped_column(
        ForeignKey("lessons.id", ondelete="CASCADE"), unique=True, nullable=False, index=True
    )
    user_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)

    score_pct: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    strong_areas: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    weak_areas: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    recommended_next: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    narrative_feedback: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)

    lesson: Mapped["Lesson"] = relationship(back_populates="report")


class Escalation(Base):
    """A lesson paused for a human teacher, and what became of it.

    open -> continued (learner resumed) -> resolved | closed (moved on unmastered)
    open -> skipped (learner skipped the concept); skipped/closed -> resolved on relearn
    """

    __tablename__ = "escalations"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    lesson_id: Mapped[str] = mapped_column(
        ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    node_id: Mapped[str] = mapped_column(String(80), nullable=False)
    concept: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="open", nullable=False)
    reason: Mapped[Optional[str]] = mapped_column(Text)
    resolution: Mapped[Optional[str]] = mapped_column(Text)
    mentor_notified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    opened_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    continued_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    closed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)


class SafetyReview(Base):
    """A guardrail decision a person should see: held for review, refused, or a
    learner who may need support. Text is stored PII-redacted, never raw.

    pending -> approved (allowed; becomes a safe example) | rejected (becomes an unsafe example)
    blocked / support are recorded for audit; support items are urgent for mentors.
    """

    __tablename__ = "safety_reviews"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    lesson_id: Mapped[Optional[str]] = mapped_column(ForeignKey("lessons.id", ondelete="SET NULL"), index=True)
    document_id: Mapped[Optional[str]] = mapped_column(ForeignKey("documents.id", ondelete="SET NULL"))
    surface: Mapped[str] = mapped_column(String(30), nullable=False)
    action: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False, index=True)
    category: Mapped[Optional[str]] = mapped_column(String(40))
    severity: Mapped[Optional[str]] = mapped_column(String(20))
    text_redacted: Mapped[str] = mapped_column(Text, default="", nullable=False)
    text_hash: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    decision_json: Mapped[Optional[dict]] = mapped_column(JSONType)
    reviewer_id: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewer_note: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)


class PracticeAttempt(Base):
    """A revision answer. Never touches the lesson's score, progress or history."""

    __tablename__ = "practice_attempts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    lesson_id: Mapped[str] = mapped_column(
        ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False, index=True
    )
    interaction_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    answer: Mapped[str] = mapped_column(Text, nullable=False)
    correct: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    feedback_text: Mapped[Optional[str]] = mapped_column(Text)
    answered_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class LessonEvent(Base):
    """Append-only timeline of everything that happened in a lesson."""

    __tablename__ = "lesson_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    lesson_id: Mapped[str] = mapped_column(
        ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False, index=True
    )
    event_type: Mapped[str] = mapped_column(String(50), nullable=False)
    node_id: Mapped[Optional[str]] = mapped_column(String(80))
    payload: Mapped[Optional[dict]] = mapped_column(JSONType)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False, index=True)

    lesson: Mapped["Lesson"] = relationship(back_populates="events")

    __table_args__ = (
        # Keyset pagination of a lesson's timeline:
        #   WHERE lesson_id = :l AND (occurred_at, id) < (:t, :i)
        #   ORDER BY occurred_at DESC, id DESC LIMIT :n
        # is a single index range scan, whatever the page depth.
        Index("ix_lesson_events_keyset", "lesson_id", "occurred_at", "id"),
    )


class LearnerProfileRow(Base, TimestampMixin):
    """Rolling, cross-lesson mastery picture used by the dashboard and planner."""

    __tablename__ = "learner_profiles"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    strong_concepts: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    weak_concepts: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    current_learning_path: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    misconception_counts: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)

    lessons_started: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    lessons_completed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_questions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    correct_questions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_learning_sec: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)

    streak_days: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    longest_streak: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_active_date: Mapped[Optional[str]] = mapped_column(String(10))

    user: Mapped["User"] = relationship(back_populates="profile")


# --------------------------------------------------------------------------
# Production plumbing: durable render jobs, idempotency keys, outbox
# --------------------------------------------------------------------------

RENDER_ACTIVE_STATUSES = ("queued", "running")


class RenderJob(Base, TimestampMixin):
    """A lesson-video render, executed by a worker with retries and a lease.

    queued -> running(tts|avatar|mux) -> succeeded | failed (retry scheduled) -> dead (DLQ)
    A worker that dies mid-job stops renewing ``lease_expires_at``; the job is
    then claimable again, so execution is at-least-once and every stage writes
    to a path keyed by (job_id, stage) so a retry overwrites, never duplicates.
    """

    __tablename__ = "render_jobs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    # Null only for ad-hoc renders (scripts, diagnostics) outside a lesson.
    user_id: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    lesson_id: Mapped[Optional[str]] = mapped_column(ForeignKey("lessons.id", ondelete="CASCADE"), index=True)
    node_id: Mapped[str] = mapped_column(String(80), nullable=False)

    status: Mapped[str] = mapped_column(String(20), default="queued", nullable=False)
    stage: Mapped[str] = mapped_column(String(20), default="queued", nullable=False)
    progress_pct: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)

    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    run_after: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    lease_owner: Mapped[Optional[str]] = mapped_column(String(80))
    lease_expires_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)

    # Set when the job was created through an Idempotency-Key request.
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(255))
    payload: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    result: Mapped[Optional[dict]] = mapped_column(JSONType)
    degraded: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    error_code: Mapped[Optional[str]] = mapped_column(String(60))
    error: Mapped[Optional[str]] = mapped_column(Text)
    started_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    finished_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)

    __table_args__ = (
        # The worker's claim query and the ops dashboard only ever look at the
        # handful of live jobs; a partial index keeps that O(live), not O(all).
        Index(
            "ix_render_jobs_active",
            "status",
            "run_after",
            postgresql_where=text("status IN ('queued', 'running')"),
            sqlite_where=text("status IN ('queued', 'running')"),
        ),
        Index("ix_render_jobs_lesson_node", "lesson_id", "node_id", "created_at"),
        UniqueConstraint("user_id", "idempotency_key", name="uq_render_jobs_idempotency"),
    )


class IdempotencyKey(Base):
    """Stored outcome of a POST made with an ``Idempotency-Key`` header.

    The (user_id, key) primary key is the arbiter: two concurrent requests race
    on the INSERT and exactly one wins, even with Redis down.
    """

    __tablename__ = "idempotency_keys"

    user_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    endpoint: Mapped[str] = mapped_column(String(200), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="in_progress", nullable=False)
    response_code: Mapped[Optional[int]] = mapped_column(Integer)
    response_body: Mapped[Optional[dict]] = mapped_column(JSONType)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, index=True)


class OutboxEvent(Base):
    """Transactional outbox: written in the SAME transaction as the state
    change it describes, then relayed to the event stream. "State changed" and
    "event recorded" can therefore never disagree (no dual write)."""

    __tablename__ = "outbox"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    topic: Mapped[str] = mapped_column(String(120), nullable=False)
    event_type: Mapped[str] = mapped_column(String(60), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    published_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    __table_args__ = (
        # The relay polls "oldest unpublished first"; published rows (the vast
        # majority) are not in this index at all.
        Index(
            "ix_outbox_unpublished",
            "id",
            postgresql_where=text("published_at IS NULL"),
            sqlite_where=text("published_at IS NULL"),
        ),
    )


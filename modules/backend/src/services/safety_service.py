"""Guardrails for the backend: check what learners send and what the AI writes,
and keep a human in the loop for everything uncertain.

    decision = safety_service.guard(db, user, text, "lesson_topic", lang=...)
    if decision is not None:           # stopped: tell the learner decision.message(lang)

Allowed text comes back as `None` (carry on); the caller should still use
`redacted(...)` before storing or sending text onwards. A reviewer's approval of
a held item lets the same text through for that learner afterwards, and both
approvals and rejections become examples the classifier learns from.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.backend.src.db.models import SafetyReview, User

logger = logging.getLogger(__name__)

# Actions that stop the request. allow_flagged lets it through but is recorded.
STOPPING = ("block", "review", "support")


class GuardrailStop(Exception):
    """Raised by callers that prefer an exception; carries the decision and review row."""

    def __init__(self, decision, review: Optional[SafetyReview]):
        super().__init__(decision.action)
        self.decision, self.review = decision, review


def _engine():
    from modules.guardrails.src.engine import get_engine
    return get_engine()


def _hash(text: str) -> str:
    from modules.guardrails.src.normalize import canonical
    return hashlib.sha1(canonical(text).lower().encode("utf-8")).hexdigest()


def _approved_before(db: Session, user: User, surface: str, text_hash: str) -> bool:
    return db.scalar(
        select(SafetyReview.id).where(
            SafetyReview.user_id == user.id, SafetyReview.surface == surface,
            SafetyReview.text_hash == text_hash, SafetyReview.status == "approved",
        ).limit(1)
    ) is not None


def check(text: str, surface: str, session_id: Optional[str] = None):
    """The engine's decision, or None if the guardrails themselves fail (logged; never blocks a lesson)."""
    try:
        return _engine().check(text, surface, session_id=session_id)
    except Exception:
        logger.exception("Guardrail check failed on %s; allowing", surface)
        return None


def guard(db: Session, user: User, text: str, surface: str, lesson_id: Optional[str] = None,
          document_id: Optional[str] = None):
    """Check `text`. Returns None when it may proceed, else the stopping decision
    (a SafetyReview row has been recorded for it)."""
    decision = check(text, surface, session_id=lesson_id)
    if decision is None or decision.action not in STOPPING and decision.action != "allow_flagged":
        return None
    text_hash = _hash(decision.text)
    if decision.action in ("review", "block") and _approved_before(db, user, surface, text_hash):
        return None  # a person already cleared this exact text for this learner
    record(db, user, decision, text_hash, lesson_id=lesson_id, document_id=document_id)
    return decision if decision.action in STOPPING else None


def check_document(chunks: list, document_id: Optional[str] = None):
    """Chunk-wise document decision, or None if the guardrails fail (logged)."""
    try:
        return _engine().check_document(chunks, session_id=document_id)
    except Exception:
        logger.exception("Guardrail document check failed; allowing")
        return None


def redacted(text: str) -> str:
    """Text with personal information replaced by placeholders."""
    from modules.guardrails.src import pii
    return pii.redact(text or "")[0]


def record(db: Session, user: User, decision, text_hash: str, lesson_id=None, document_id=None) -> SafetyReview:
    status = {"review": "pending", "support": "pending", "block": "blocked"}.get(decision.action, "flagged")
    row = SafetyReview(
        user_id=user.id, lesson_id=lesson_id, document_id=document_id, surface=decision.surface,
        action=decision.action, status=status, category=decision.category, severity=decision.severity,
        text_redacted=decision.text[:4000], text_hash=text_hash, decision_json=decision.audit(),
    )
    db.add(row)
    db.flush()
    return row


def as_dict(row: SafetyReview, learner: Optional[User] = None) -> dict:
    return {
        "id": row.id, "surface": row.surface, "action": row.action, "status": row.status,
        "category": row.category, "severity": row.severity, "text": row.text_redacted,
        "decision": row.decision_json or {}, "lesson_id": row.lesson_id, "document_id": row.document_id,
        "learner": learner.full_name if learner else "", "learner_email": learner.email if learner else "",
        "reviewer_note": row.reviewer_note,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "reviewed_at": row.reviewed_at.isoformat() if row.reviewed_at else None,
    }


def decide(db: Session, row: SafetyReview, reviewer: User, approve: bool, note: str = "",
           category: Optional[str] = None) -> SafetyReview:
    """A person's verdict. It settles this item and teaches the classifier."""
    row.status = "approved" if approve else "rejected"
    row.reviewer_id = reviewer.id
    row.reviewer_note = (note or "")[:1000] or None
    row.reviewed_at = datetime.now(timezone.utc)
    if row.document_id:
        # A held upload becomes usable (or stays out) with the verdict.
        from modules.backend.src.db.models import Document
        doc = db.get(Document, row.document_id)
        if doc is not None and doc.status in ("review", "rejected"):
            doc.status = "ready" if approve else "rejected"
            doc.error = None if approve else doc.error
    cat = category or row.category
    if cat and row.text_redacted:
        try:
            from modules.guardrails.src import feedback
            feedback.add(cat, row.text_redacted, "safe" if approve else "unsafe")
            _engine().forget()  # cached decisions predate what was just learned
        except Exception:
            logger.exception("Could not record reviewer feedback for %s", row.id)
    db.flush()
    return row

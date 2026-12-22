"""``Idempotency-Key`` support for unsafe POSTs (the Stripe pattern).

Flow for a request carrying ``Idempotency-Key: K`` from user U:

1. ``INSERT (U, K, request_hash, status='in_progress')`` in its own committed
   transaction. The composite primary key makes this the race arbiter: of 50
   concurrent identical requests exactly one INSERT succeeds.
2. The losers read the existing row:
   * same hash, ``completed``  -> replay the stored status + body (no side effects)
   * same hash, ``in_progress`` -> ``409 IDEMPOTENCY_IN_PROGRESS`` (+ Retry-After)
   * different hash            -> ``422 IDEMPOTENCY_KEY_REUSED``
3. The winner runs the handler and stores the response with the key. Only
   2xx/4xx outcomes are stored; on a 5xx/crash the key is released so the
   client's retry can actually retry (storing a 500 would make a transient
   failure permanent).

The DB is the source of truth so this keeps working with Redis down.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from modules.backend.src.config import settings
from modules.backend.src.core import metrics
from modules.backend.src.core.errors import AppError, ErrorCode
from modules.backend.src.db.base import SessionLocal
from modules.backend.src.db.models import IdempotencyKey

logger = logging.getLogger(__name__)

HEADER = "Idempotency-Key"
MAX_KEY_LEN = 255
# An in-progress marker older than this belongs to a request that crashed
# (process killed between claiming the key and storing the response). The
# next retry takes it over. Handlers whose side effect must stay unique even
# then (render jobs) also carry the key on their own row under a UNIQUE
# constraint, so a takeover finds the existing job instead of creating one.
STALE_IN_PROGRESS = timedelta(seconds=60)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def request_fingerprint(method: str, path: str, body: Any) -> str:
    raw = json.dumps({"m": method, "p": path, "b": body}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def read_key(request: Request, required: bool = False) -> Optional[str]:
    key = (request.headers.get(HEADER) or "").strip()
    if not key:
        if required:
            raise AppError(400, ErrorCode.BAD_REQUEST, f"The {HEADER} header is required for this request.")
        return None
    if len(key) > MAX_KEY_LEN:
        raise AppError(400, ErrorCode.BAD_REQUEST, f"{HEADER} must be at most {MAX_KEY_LEN} characters.")
    return key


def _claim(db: Session, user_id: str, key: str, endpoint: str, fingerprint: str) -> Optional[IdempotencyKey]:
    """Insert and COMMIT the in-progress marker. Returns None if we won, else the existing row.

    Uses the request's own session on purpose: opening a second pooled
    connection per request deadlocks under load (every pool slot held by a
    request that is waiting for one more connection). Found by the
    50-parallel-POST test.
    """
    now = datetime.now(timezone.utc)
    existing = db.get(IdempotencyKey, (user_id, key))
    if existing is not None and _aware(existing.expires_at) < now:
        db.delete(existing)  # expired: the key may be reused
        db.commit()
        existing = None
    if (
        existing is not None
        and existing.status == "in_progress"
        and existing.request_hash == fingerprint
        and _aware(existing.created_at) < now - STALE_IN_PROGRESS
    ):
        existing.created_at = now  # take over an abandoned attempt
        db.commit()
        return None
    if existing is not None:
        return existing
    db.add(IdempotencyKey(
        user_id=user_id, key=key, endpoint=endpoint, request_hash=fingerprint, status="in_progress",
        created_at=now, expires_at=now + timedelta(hours=settings.idempotency_ttl_hours),
    ))
    try:
        db.commit()
        return None
    except IntegrityError:
        db.rollback()
        return db.get(IdempotencyKey, (user_id, key))


def _store(db: Session, user_id: str, key: str, status_code: int, body: Any) -> None:
    row = db.get(IdempotencyKey, (user_id, key))
    if row is None:
        return
    row.status = "completed"
    row.response_code = status_code
    row.response_body = jsonable_encoder(body)
    db.commit()


def _release(db: Session, user_id: str, key: str) -> None:
    db.execute(delete(IdempotencyKey).where(IdempotencyKey.user_id == user_id, IdempotencyKey.key == key))
    db.commit()


def run_idempotent(
    request: Request,
    db: Session,
    user_id: str,
    body: Any,
    handler: Callable[[], tuple[int, Any]],
    required: bool = False,
) -> JSONResponse | Any:
    """Execute ``handler`` at most once per (user, Idempotency-Key).

    ``handler`` returns ``(status_code, json_body)`` and must commit its own
    side effects on ``db`` before returning, so the stored response never
    describes work that was rolled back.
    """
    from fastapi import HTTPException

    from modules.backend.src.core.errors import error_body

    key = read_key(request, required=required)
    if key is None:
        status_code, payload = handler()
        return JSONResponse(status_code=status_code, content=jsonable_encoder(payload))

    endpoint = f"{request.method} {request.url.path}"
    fingerprint = request_fingerprint(request.method, request.url.path, body)
    existing = _claim(db, user_id, key, endpoint, fingerprint)
    if existing is not None:
        if existing.request_hash != fingerprint:
            raise AppError(422, ErrorCode.IDEMPOTENCY_KEY_REUSED,
                           "This Idempotency-Key was already used with a different request.")
        if existing.status != "completed":
            raise AppError(409, ErrorCode.IDEMPOTENCY_IN_PROGRESS,
                           "An identical request is still being processed.", headers={"Retry-After": "1"})
        metrics.IDEMPOTENT_REPLAYS.inc()
        return JSONResponse(status_code=existing.response_code or 200, content=existing.response_body,
                            headers={"Idempotent-Replayed": "true"})

    try:
        status_code, payload = handler()
    except HTTPException as exc:
        db.rollback()
        if exc.status_code < 500:
            code = exc.code if isinstance(exc, AppError) else None
            details = exc.details if isinstance(exc, AppError) else None
            _store(db, user_id, key, exc.status_code, error_body(exc.status_code, str(exc.detail), code, details))
        else:
            _release(db, user_id, key)
        raise
    except Exception:
        db.rollback()
        _release(db, user_id, key)
        raise
    _store(db, user_id, key, status_code, payload)
    return JSONResponse(status_code=status_code, content=jsonable_encoder(payload))


def purge_expired() -> int:
    with SessionLocal() as db:
        result = db.execute(delete(IdempotencyKey).where(IdempotencyKey.expires_at < datetime.now(timezone.utc)))
        db.commit()
        return result.rowcount or 0

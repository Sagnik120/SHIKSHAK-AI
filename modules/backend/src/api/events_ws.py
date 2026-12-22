"""Lesson event stream: keyset-paginated history (REST) + resumable live feed (WS).

REST
    GET /api/v1/lessons/{lesson_id}/events?cursor=<opaque>&limit=50
        -> {"items": [...newest first...], "next_cursor": "...", "has_more": bool}
    (``?offset=`` still works for old clients and as the benchmark baseline,
    but is deprecated: its cost grows with page depth.)

WebSocket  /api/v1/ws/lessons/{lesson_id}/events?token=<access JWT>[&last_id=<id>]
    server -> {"type": "welcome", "last_id": "...", "heartbeat_sec": 20}
    server -> {"type": "event", "id": "1734-0", "event": "render_progress", "data": {...}}
    server -> {"type": "ping"}                      client -> {"type": "pong"}
    client -> {"type": "resume", "last_id": "..."}  (replays the gap, then live)
    server -> {"type": "resync_required", ...}      (gap older than the stream keeps:
                                                     refetch via REST, then resume)
    server -> {"type": "auth_expiring", "expires_in": 55}
    client -> {"type": "auth", "token": "<new access JWT>"}  -> {"type": "auth_ok"}
    close 4001 = auth expired/invalid, 4003 = forbidden, 4008 = idle (no pong)

Events carry stream ids that only increase, so the client keeps the last id
it processed and dedupes on ``data.outbox_id`` (delivery is at-least-once).
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from sqlalchemy import literal, select, tuple_
from sqlalchemy.orm import Session

from modules.backend.src.config import settings
from modules.backend.src.core import event_bus, metrics
from modules.backend.src.core.errors import AppError, ErrorCode
from modules.backend.src.core.pagination import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    decode_cursor,
    encode_cursor,
    page,
    parse_ts,
)
from modules.backend.src.db.base import SessionLocal, get_db
from modules.backend.src.db.models import Lesson, LessonEvent, User
from modules.backend.src.deps import get_current_user
from modules.backend.src.security import decode_token

logger = logging.getLogger(__name__)
router = APIRouter(tags=["events"])

AUTH_WARNING_SEC = 60
CLOSE_AUTH = 4001
CLOSE_FORBIDDEN = 4003
CLOSE_IDLE = 4008


class LessonEventOut(BaseModel):
    id: int
    event_type: str
    node_id: Optional[str]
    payload: dict
    occurred_at: str


class LessonEventPage(BaseModel):
    items: list[LessonEventOut]
    next_cursor: Optional[str]
    has_more: bool


def _event_out(e: LessonEvent) -> dict:
    return {
        "id": e.id,
        "event_type": e.event_type,
        "node_id": e.node_id,
        "payload": e.payload or {},
        "occurred_at": e.occurred_at.isoformat(),
    }


@router.get("/lessons/{lesson_id}/events", response_model=LessonEventPage)
def lesson_events(
    lesson_id: str,
    cursor: Optional[str] = Query(default=None, description="Opaque cursor from a previous page"),
    limit: int = Query(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    offset: Optional[int] = Query(default=None, ge=0, deprecated=True,
                                  description="Deprecated OFFSET paging (benchmark baseline)"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db, scope="function"),
):
    """A lesson's timeline, newest first, with keyset pagination.

    Uses ix_lesson_events_keyset (lesson_id, occurred_at, id): the page is one
    index range scan at any depth, and ties on occurred_at are broken by id so
    no row is ever skipped or repeated between pages.
    """
    lesson = db.get(Lesson, lesson_id)
    if lesson is None or lesson.user_id != user.id:
        raise AppError(404, ErrorCode.LESSON_NOT_FOUND, "Lesson not found.")

    query = select(LessonEvent).where(LessonEvent.lesson_id == lesson.id)
    order = (LessonEvent.occurred_at.desc(), LessonEvent.id.desc())

    if cursor:
        c = decode_cursor(cursor, ("t", "i"))
        ts = parse_ts(c["t"])
        query = query.where(
            tuple_(LessonEvent.occurred_at, LessonEvent.id)
            < tuple_(literal(ts, type_=LessonEvent.occurred_at.type), literal(int(c["i"])))
        )
        rows = db.scalars(query.order_by(*order).limit(limit + 1)).all()
    elif offset is not None:
        rows = db.scalars(query.order_by(*order).offset(offset).limit(limit + 1)).all()
    else:
        rows = db.scalars(query.order_by(*order).limit(limit + 1)).all()

    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = None
    if has_more and rows:
        last = rows[-1]
        next_cursor = encode_cursor({"t": last.occurred_at.isoformat(), "i": last.id})
    return page([_event_out(r) for r in rows], next_cursor)


# ---------------------------------------------------------------------------
# WebSocket
# ---------------------------------------------------------------------------

def _authenticate(token: Optional[str], ticket: Optional[str], lesson_id: str) -> tuple[Optional[dict], int]:
    """Returns (claims, close_code). Accepts an access JWT or a lesson WS ticket."""
    claims = None
    if token:
        claims = decode_token(token, expected_type="access")
    elif ticket:
        claims = decode_token(ticket, expected_type="ws_ticket")
        if claims and claims.get("lesson_id") != lesson_id:
            claims = None
    if not claims:
        return None, CLOSE_AUTH
    with SessionLocal() as db:
        user = db.get(User, claims.get("sub"))
        if not user or not user.is_active or not user.is_verified:
            return None, CLOSE_AUTH
        if claims.get("type") == "access" and claims.get("ver", 1) != user.token_version:
            return None, CLOSE_AUTH
        lesson = db.get(Lesson, lesson_id)
        if lesson is None or lesson.user_id != user.id:
            return None, CLOSE_FORBIDDEN
    return claims, 0


@router.websocket("/ws/lessons/{lesson_id}/events")
async def lesson_event_stream(
    websocket: WebSocket,
    lesson_id: str,
    token: Optional[str] = Query(default=None),
    ticket: Optional[str] = Query(default=None),
    last_id: Optional[str] = Query(default=None),
):
    claims, code = await asyncio.get_running_loop().run_in_executor(
        None, _authenticate, token, ticket, lesson_id
    )
    await websocket.accept()
    if not claims:
        await websocket.close(code=code, reason="unauthorized")
        return

    bus = event_bus.get_bus()
    topic = event_bus.topic_for_lesson(lesson_id)
    heartbeat = max(1, settings.ws_heartbeat_sec)
    state = {
        "cursor": None,
        "exp": float(claims.get("exp") or 0),
        "warned": False,
        "last_seen": time.monotonic(),
        "sub": claims.get("sub"),
    }
    send_lock = asyncio.Lock()
    metrics.WS_CONNECTIONS.inc()

    async def send(msg: dict) -> None:
        async with send_lock:
            await websocket.send_json(msg)

    async def replay_from(after: str) -> None:
        oldest = bus.oldest_id(topic)
        if oldest and event_bus.parse_id(after) < event_bus.parse_id(oldest):
            # Some of the gap may have been trimmed (MAXLEN): tell the client
            # to refetch history over REST rather than silently lose events.
            await send({"type": "resync_required", "oldest_id": oldest,
                        "history_url": f"{settings.api_v1_str}/lessons/{lesson_id}/events"})
        events = bus.range_after(topic, after)
        for e in events:
            await send({"type": "event", "id": e.id, "event": e.type, "data": e.data})
            metrics.WS_EVENTS_SENT.labels("replay").inc()
        state["cursor"] = events[-1].id if events else (state["cursor"] or after)

    async def reader() -> None:
        while True:
            msg = await websocket.receive_json()
            state["last_seen"] = time.monotonic()
            kind = (msg or {}).get("type")
            if kind == "resume" and msg.get("last_id"):
                await replay_from(str(msg["last_id"]))
            elif kind == "auth" and msg.get("token"):
                fresh = decode_token(str(msg["token"]), expected_type="access")
                if fresh and fresh.get("sub") == state["sub"]:
                    state["exp"] = float(fresh.get("exp") or 0)
                    state["warned"] = False
                    await send({"type": "auth_ok", "expires_in": int(state["exp"] - time.time())})
                else:
                    await send({"type": "auth_failed"})
            # "pong" and anything else just count as liveness.

    reader_task: Optional[asyncio.Task] = None
    try:
        current_last = bus.last_id(topic) or "0-0"
        await send({"type": "welcome", "last_id": current_last, "heartbeat_sec": heartbeat})
        if last_id:
            await replay_from(last_id)
        else:
            state["cursor"] = current_last
        reader_task = asyncio.create_task(reader())
        last_ping = time.monotonic()

        while True:
            if reader_task.done():
                reader_task.result()  # re-raise disconnects
                break
            events = await bus.wait(topic, state["cursor"], timeout=1.0)
            for e in events:
                if event_bus.parse_id(e.id) <= event_bus.parse_id(state["cursor"] or "0-0"):
                    continue  # already delivered by a replay
                await send({"type": "event", "id": e.id, "event": e.type, "data": e.data})
                metrics.WS_EVENTS_SENT.labels("live").inc()
                state["cursor"] = e.id

            now_mono, now_wall = time.monotonic(), time.time()
            if now_mono - last_ping >= heartbeat:
                await send({"type": "ping", "ts": int(now_wall)})
                last_ping = now_mono
            if now_mono - state["last_seen"] > heartbeat * 3:
                await websocket.close(code=CLOSE_IDLE, reason="idle")
                break
            if state["exp"]:
                remaining = state["exp"] - now_wall
                if remaining <= 0:
                    await websocket.close(code=CLOSE_AUTH, reason="token expired")
                    break
                if remaining <= AUTH_WARNING_SEC and not state["warned"]:
                    state["warned"] = True
                    await send({"type": "auth_expiring", "expires_in": int(remaining)})
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.debug("Event stream for lesson %s ended", lesson_id, exc_info=True)
    finally:
        metrics.WS_CONNECTIONS.dec()
        if reader_task is not None and not reader_task.done():
            reader_task.cancel()

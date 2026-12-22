"""Transactional outbox, relay, and the resumable lesson event WebSocket."""
import time

import jwt
import pytest
from starlette.websockets import WebSocketDisconnect

from modules.backend.src.config import settings
from modules.backend.src.core import event_bus, outbox
from modules.backend.src.db.base import SessionLocal
from modules.backend.src.db.models import Lesson, OutboxEvent
from modules.backend.src.services import lesson_service

API = "/api/v1"
pytestmark = pytest.mark.usefixtures("no_inprocess_workers")


def _ws_url(lesson_id, token, last_id=None):
    url = f"{API}/ws/lessons/{lesson_id}/events?token={token}"
    return url + (f"&last_id={last_id}" if last_id else "")


def _recv_until(ws, kind, limit=20):
    for _ in range(limit):
        msg = ws.receive_json()
        if msg["type"] == kind:
            return msg
    raise AssertionError(f"no {kind} message")


# --- outbox -------------------------------------------------------------------

def test_log_event_writes_the_outbox_row_in_the_same_transaction(me, make_lesson):
    lesson = make_lesson(me["id"])
    with SessionLocal() as db:
        lesson_service.log_event(db, db.get(Lesson, lesson.id), "quiz_started", node_id="n0")
        db.rollback()  # the state change is abandoned...
    with SessionLocal() as db:
        assert db.query(OutboxEvent).count() == 0  # ...so the event never existed

    with SessionLocal() as db:
        lesson_service.log_event(db, db.get(Lesson, lesson.id), "quiz_started", node_id="n0")
        db.commit()
    with SessionLocal() as db:
        row = db.query(OutboxEvent).one()
        assert row.topic == f"lesson:{lesson.id}" and row.published_at is None
        assert row.payload["node_id"] == "n0" and row.payload["event_id"]


def test_relay_publishes_in_order_once_and_marks_rows(me, make_lesson):
    lesson = make_lesson(me["id"])
    with SessionLocal() as db:
        lsn = db.get(Lesson, lesson.id)
        for i in range(5):
            lesson_service.log_event(db, lsn, "answer_graded", payload={"i": i})
        db.commit()

    assert outbox.relay_once() == 5
    assert outbox.relay_once() == 0  # nothing re-published
    events = event_bus.memory_bus().range_after(event_bus.topic_for_lesson(lesson.id), None)
    assert [e.data["payload"]["i"] for e in events] == [0, 1, 2, 3, 4]
    assert len({e.data["outbox_id"] for e in events}) == 5  # dedupe key for at-least-once
    assert outbox.pending_count() == 0


def test_relay_keeps_rows_when_the_stream_is_down(me, make_lesson, monkeypatch):
    lesson = make_lesson(me["id"])
    with SessionLocal() as db:
        lesson_service.log_event(db, db.get(Lesson, lesson.id), "x")
        db.commit()

    class Down:
        name = "down"

        def publish(self, *_a):
            raise ConnectionError("stream unavailable")

    monkeypatch.setattr(event_bus, "get_bus", lambda: Down())
    assert outbox.relay_once() == 0 and outbox.pending_count() == 1
    monkeypatch.undo()
    assert outbox.relay_once() == 1  # delivered once the stream is back


# --- WebSocket ------------------------------------------------------------

def test_ws_streams_live_events_and_resumes_without_loss(client, verified_user, me, make_lesson):
    lesson = make_lesson(me["id"])
    topic = event_bus.topic_for_lesson(lesson.id)
    token = verified_user["access_token"]

    with client.websocket_connect(_ws_url(lesson.id, token)) as ws:
        welcome = ws.receive_json()
        assert welcome["type"] == "welcome" and welcome["heartbeat_sec"] == settings.ws_heartbeat_sec
        event_bus.publish(topic, "lesson_ready", {"n": 1})
        first = _recv_until(ws, "event")
        assert first["event"] == "lesson_ready" and first["data"] == {"n": 1}
    last_seen = first["id"]

    # While the client is offline, three more events happen.
    missed = [event_bus.publish(topic, "render_progress", {"n": n}) for n in (2, 3, 4)]

    with client.websocket_connect(_ws_url(lesson.id, token, last_id=last_seen)) as ws:
        ws.receive_json()  # welcome
        replayed = [_recv_until(ws, "event") for _ in range(3)]
        assert [m["id"] for m in replayed] == missed  # exactly the gap, in order
        event_bus.publish(topic, "quiz_start", {"n": 5})
        live = _recv_until(ws, "event")
        assert live["data"] == {"n": 5}  # and then live again, no duplicates


def test_ws_resume_message_replays_mid_connection(client, verified_user, me, make_lesson):
    lesson = make_lesson(me["id"])
    topic = event_bus.topic_for_lesson(lesson.id)
    ids = [event_bus.publish(topic, "e", {"n": n}) for n in range(4)]
    with client.websocket_connect(_ws_url(lesson.id, verified_user["access_token"])) as ws:
        ws.receive_json()
        ws.send_json({"type": "resume", "last_id": ids[1]})
        got = [_recv_until(ws, "event")["data"]["n"] for _ in range(2)]
        assert got == [2, 3]


def test_ws_asks_for_resync_when_the_gap_was_trimmed(client, verified_user, me, make_lesson):
    lesson = make_lesson(me["id"])
    topic = event_bus.topic_for_lesson(lesson.id)
    bus = event_bus.memory_bus()
    old_max = bus._maxlen
    bus._maxlen = 3
    bus._streams.pop(topic, None)
    try:
        first = bus.publish(topic, "e", {"n": 0})
        for n in range(1, 6):
            bus.publish(topic, "e", {"n": n})
        with client.websocket_connect(_ws_url(lesson.id, verified_user["access_token"], last_id=first)) as ws:
            ws.receive_json()
            resync = _recv_until(ws, "resync_required")
            assert resync["history_url"].endswith(f"/lessons/{lesson.id}/events")
    finally:
        bus._maxlen = old_max


def test_ws_rejects_bad_tokens_and_other_peoples_lessons(client, verified_user, me, make_lesson, db):
    from modules.backend.src.db.models import User

    lesson = make_lesson(me["id"])
    with client.websocket_connect(_ws_url(lesson.id, "not-a-jwt")) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 4001

    other = User(email="z@example.com", password_hash="x", full_name="Z", is_verified=True)
    db.add(other)
    db.commit()
    theirs = make_lesson(other.id)
    with client.websocket_connect(_ws_url(theirs.id, verified_user["access_token"])) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 4003


def test_ws_warns_before_token_expiry_and_accepts_a_refreshed_token(client, verified_user, me, make_lesson):
    lesson = make_lesson(me["id"])
    claims = jwt.decode(verified_user["access_token"], settings.secret_key, algorithms=["HS256"])
    claims["exp"] = int(time.time()) + 30  # expires soon
    short = jwt.encode(claims, settings.secret_key, algorithm="HS256")

    with client.websocket_connect(_ws_url(lesson.id, short)) as ws:
        ws.receive_json()
        warning = _recv_until(ws, "auth_expiring")
        assert 0 < warning["expires_in"] <= 60
        ws.send_json({"type": "auth", "token": verified_user["access_token"]})
        ok = _recv_until(ws, "auth_ok")
        assert ok["expires_in"] > 60  # socket kept, not dropped


def test_ws_heartbeat_pings(client, verified_user, me, make_lesson, monkeypatch):
    monkeypatch.setattr(settings, "ws_heartbeat_sec", 1)
    lesson = make_lesson(me["id"])
    with client.websocket_connect(_ws_url(lesson.id, verified_user["access_token"])) as ws:
        ws.receive_json()
        assert _recv_until(ws, "ping")["ts"] > 0
        ws.send_json({"type": "pong"})


def test_events_cross_replicas_through_redis_streams(client, verified_user, me, make_lesson, fake_redis):
    """Replica A publishes, a socket on replica B (same Redis) receives it, and
    a client that reconnects to B resumes from the id A assigned."""
    lesson = make_lesson(me["id"])
    topic = event_bus.topic_for_lesson(lesson.id)
    replica_a = event_bus.RedisStreamBus(fake_redis)

    with client.websocket_connect(_ws_url(lesson.id, verified_user["access_token"])) as ws:
        assert ws.receive_json()["type"] == "welcome"
        replica_a.publish(topic, "lesson_ready", {"from": "A"})
        got = _recv_until(ws, "event")
        assert got["data"] == {"from": "A"}
    gap = replica_a.publish(topic, "render_progress", {"pct": 50})
    with client.websocket_connect(_ws_url(lesson.id, verified_user["access_token"], last_id=got["id"])) as ws:
        ws.receive_json()
        assert _recv_until(ws, "event")["id"] == gap


def test_outbox_to_socket_end_to_end(client, verified_user, me, make_lesson):
    """A committed state change reaches a connected client via outbox -> relay -> stream."""
    lesson = make_lesson(me["id"])
    with client.websocket_connect(_ws_url(lesson.id, verified_user["access_token"])) as ws:
        ws.receive_json()
        with SessionLocal() as db:
            lesson_service.log_event(db, db.get(Lesson, lesson.id), "node_mastered", node_id="n2")
            db.commit()
        msg = _recv_until(ws, "event")  # the app's in-process relay delivers it
        assert msg["event"] == "node_mastered" and msg["data"]["node_id"] == "n2"
        assert msg["data"]["outbox_id"]

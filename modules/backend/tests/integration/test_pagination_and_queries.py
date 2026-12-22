"""Keyset pagination correctness and N+1 query elimination."""
from datetime import datetime, timedelta, timezone

from modules.backend.src.db.models import Escalation, LessonEvent, ReportRow

API = "/api/v1"


def _seed_events(db, lesson_id: str, n: int, ties_every: int = 3):
    """n events; every `ties_every` share one timestamp to exercise the id tie-break."""
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(n):
        db.add(LessonEvent(lesson_id=lesson_id, event_type="answer_graded", node_id="n0",
                           payload={"i": i}, occurred_at=base + timedelta(seconds=i // ties_every)))
    db.commit()


def _walk(client, headers, lesson_id, limit):
    seen, cursor, pages = [], None, 0
    while True:
        url = f"{API}/lessons/{lesson_id}/events?limit={limit}" + (f"&cursor={cursor}" if cursor else "")
        body = client.get(url, headers=headers).json()
        seen.extend(item["id"] for item in body["items"])
        pages += 1
        if not body["has_more"]:
            assert body["next_cursor"] is None
            return seen, pages
        cursor = body["next_cursor"]


def test_keyset_pages_cover_every_row_once_in_order(client, auth_headers, me, make_lesson, db):
    lesson = make_lesson(me["id"])
    _seed_events(db, lesson.id, 137)
    seen, pages = _walk(client, auth_headers, lesson.id, limit=20)

    expected = [e.id for e in db.query(LessonEvent).filter_by(lesson_id=lesson.id)
                .order_by(LessonEvent.occurred_at.desc(), LessonEvent.id.desc())]
    assert seen == expected  # no gaps, no duplicates, despite timestamp ties
    assert len(set(seen)) == 137 and pages == 7


def test_keyset_is_stable_when_new_rows_arrive_between_pages(client, auth_headers, me, make_lesson, db):
    """OFFSET would shift and repeat a row here; a keyset cursor does not."""
    lesson = make_lesson(me["id"])
    _seed_events(db, lesson.id, 30)
    first = client.get(f"{API}/lessons/{lesson.id}/events?limit=10", headers=auth_headers).json()
    _seed_events(db, lesson.id, 5)  # newer rows land at the head of the list
    second = client.get(f"{API}/lessons/{lesson.id}/events?limit=10&cursor={first['next_cursor']}",
                        headers=auth_headers).json()
    assert not {i["id"] for i in first["items"]} & {i["id"] for i in second["items"]}


def test_offset_mode_still_works_for_old_clients(client, auth_headers, me, make_lesson, db):
    lesson = make_lesson(me["id"])
    _seed_events(db, lesson.id, 12)
    page = client.get(f"{API}/lessons/{lesson.id}/events?limit=5&offset=10", headers=auth_headers).json()
    assert len(page["items"]) == 2 and page["has_more"] is False


def test_event_history_is_owner_only_and_validates_input(client, auth_headers, make_lesson, db):
    from modules.backend.src.db.models import User

    other = User(email="other@example.com", password_hash="x", full_name="Other", is_verified=True)
    db.add(other)
    db.commit()
    lesson = make_lesson(other.id)
    resp = client.get(f"{API}/lessons/{lesson.id}/events", headers=auth_headers)
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "LESSON_NOT_FOUND"
    mine = client.get(f"{API}/lessons/{lesson.id}/events?limit=500", headers=auth_headers)
    assert mine.status_code == 422  # limit is capped at 100


def test_garbage_cursor_is_a_400(client, auth_headers, me, make_lesson):
    lesson = make_lesson(me["id"])
    resp = client.get(f"{API}/lessons/{lesson.id}/events?cursor=%%%garbage", headers=auth_headers)
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "INVALID_CURSOR"


# --- N+1 ----------------------------------------------------------------------

def _seed_lessons(db, make_lesson, user_id, n):
    for i in range(n):
        lesson = make_lesson(user_id, title=f"Lesson {i}", nodes=4)
        db.add(ReportRow(lesson_id=lesson.id, user_id=user_id, score_pct=80.0))
        if i % 2:
            db.add(Escalation(lesson_id=lesson.id, user_id=user_id, node_id="n1", concept="c", status="open"))
    db.commit()


def _count_list_queries(client, headers, query_counter):
    with query_counter as qc:
        resp = client.get(f"{API}/lessons?limit=50", headers=headers)
    assert resp.status_code == 200
    return qc.count, resp.json()


def test_lesson_list_query_count_is_constant_in_the_number_of_lessons(
        client, auth_headers, me, make_lesson, db, query_counter):
    _seed_lessons(db, make_lesson, me["id"], 3)
    small, _ = _count_list_queries(client, auth_headers, query_counter)
    _seed_lessons(db, make_lesson, me["id"], 17)
    large, body = _count_list_queries(client, auth_headers, query_counter)

    assert body["total"] == 20 and len(body["lessons"]) == 20
    assert large <= small, f"query count grew with N: {small} -> {large}"
    assert large <= 8  # auth + count + page + nodes + reports + escalations


def test_naive_strategy_shows_the_n_plus_one_it_replaced(
        client, auth_headers, me, make_lesson, db, query_counter, monkeypatch):
    _seed_lessons(db, make_lesson, me["id"], 10)
    batched, batched_body = _count_list_queries(client, auth_headers, query_counter)
    monkeypatch.setenv("LESSON_LIST_STRATEGY", "naive")
    naive, naive_body = _count_list_queries(client, auth_headers, query_counter)

    assert naive - batched >= 2 * 10, (naive, batched)  # >= 2 extra queries per lesson
    # Same response either way: the optimisation changed cost, not behaviour.
    assert naive_body == batched_body


def test_batched_summaries_pick_the_newest_open_escalation(client, auth_headers, me, make_lesson, db):
    lesson = make_lesson(me["id"])
    old = datetime.now(timezone.utc) - timedelta(days=1)
    db.add(Escalation(lesson_id=lesson.id, user_id=me["id"], node_id="n1", concept="old", status="open", opened_at=old))
    db.add(Escalation(lesson_id=lesson.id, user_id=me["id"], node_id="n2", concept="new", status="open"))
    db.add(Escalation(lesson_id=lesson.id, user_id=me["id"], node_id="n3", concept="done", status="resolved"))
    db.commit()
    row = client.get(f"{API}/lessons", headers=auth_headers).json()["lessons"][0]
    assert row["escalation"]["concept"] == "new"

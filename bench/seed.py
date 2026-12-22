"""Seed a synthetic benchmark dataset so indexes actually matter.

    DATABASE_URL=postgresql://... python bench/seed.py --events 1000000

Creates (all synthetic, no real people):
  * 1 benchmark learner  bench@shikshak.ai / BenchLearner@123 (verified)
  * --lessons lessons spread over --users learners, 4 concept nodes each,
    a report on most and an open escalation on some (B2 needs these joins)
  * --events lesson_events in total, with one HOT lesson owned by the bench
    learner holding --hot-events of them (B1 pages deep into it)

On PostgreSQL rows go in with COPY (1M rows in well under a minute) and the
tables are ANALYZEd so the planner has real statistics. Writes
bench/.fixture.json for the k6 scripts.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import random
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SEED_DEFAULT_USERS", "false")

from sqlalchemy import insert, text  # noqa: E402

from modules.backend.src.db.base import IS_POSTGRES, SessionLocal, engine, init_db  # noqa: E402
from modules.backend.src.db.models import (  # noqa: E402
    Escalation,
    Lesson,
    LessonEvent,
    LessonNodeRow,
    ReportRow,
    User,
)
from modules.backend.src.security import hash_password  # noqa: E402

BENCH_EMAIL = "bench@shikshak.ai"
BENCH_PASSWORD = "BenchLearner@123"
EVENT_TYPES = ["node_started", "segment_rendered", "question_asked", "answer_graded",
               "adaptation", "reaction", "render_progress", "node_mastered"]


def _uid() -> str:
    return uuid.uuid4().hex


def _copy_events(rows: list[tuple]) -> None:
    """COPY is ~20x faster than INSERT for bulk loads on PostgreSQL."""
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        with cur.copy("COPY lesson_events (lesson_id, event_type, node_id, payload, occurred_at) FROM STDIN") as cp:
            for r in rows:
                cp.write_row(r)
        raw.commit()
    finally:
        raw.close()


def seed(users: int, lessons: int, events: int, hot_events: int, seed_value: int) -> dict:
    rng = random.Random(seed_value)
    init_db()
    now = datetime.now(timezone.utc)
    t0 = time.perf_counter()

    with SessionLocal() as db:
        if db.query(User).filter_by(email=BENCH_EMAIL).first():
            raise SystemExit("Benchmark data already present: use a fresh database (or --reset).")
        pw = hash_password(BENCH_PASSWORD)
        bench = User(id=_uid(), email=BENCH_EMAIL, password_hash=pw, full_name="Bench Learner",
                     is_verified=True, role="student")
        others = [User(id=_uid(), email=f"learner{i}@bench.invalid", password_hash=pw,
                       full_name=f"Learner {i}", is_verified=True) for i in range(users - 1)]
        db.add_all([bench, *others])
        db.flush()
        owners = [bench.id] * 60 + [u.id for u in others]  # bench user owns ~60 lessons (B2 page)

        lesson_rows, node_rows, report_rows, esc_rows = [], [], [], []
        for i in range(lessons):
            lid = _uid()
            owner = owners[i] if i < len(owners) else rng.choice(owners)
            created = now - timedelta(days=rng.randint(0, 365), minutes=rng.randint(0, 1440))
            lesson_rows.append(dict(id=lid, user_id=owner, title=f"Synthetic lesson {i}", source="topic",
                                    topic=f"topic {i}", status=rng.choice(["completed", "in_progress", "planned"]),
                                    level="beginner", language="en", time_budget_min=15, fsm_state="CREATED",
                                    current_node_index=0, total_watch_sec=0.0, created_at=created,
                                    updated_at=created))
            for p in range(4):
                node_rows.append(dict(id=_uid(), lesson_id=lid, node_id=f"n{p}", position=p,
                                      concept=f"Concept {p}", depth="core", est_minutes=3,
                                      visual_type="diagram", checkpoint_question=False,
                                      status=rng.choice(["mastered", "pending", "completed"]), attempts=0,
                                      mastery_score=0.0, times_reexplained=0, duration_sec=0.0,
                                      script_text=f"Synthetic narration for concept {p} of lesson {i}.",
                                      visual_json={"type": "diagram", "content": f"Concept {p}"},
                                      created_at=created, updated_at=created))
            if rng.random() < 0.7:
                report_rows.append(dict(id=_uid(), lesson_id=lid, user_id=owner, score_pct=rng.uniform(40, 100),
                                        strong_areas=[], weak_areas=[], recommended_next=[],
                                        narrative_feedback="", created_at=created))
            if rng.random() < 0.2:
                esc_rows.append(dict(id=_uid(), lesson_id=lid, user_id=owner, node_id="n1", concept="Concept 1",
                                     status="open", mentor_notified=False, opened_at=created))
        for model, rows in ((Lesson, lesson_rows), (LessonNodeRow, node_rows), (ReportRow, report_rows),
                            (Escalation, esc_rows)):
            for k in range(0, len(rows), 5000):
                db.execute(insert(model), rows[k:k + 5000])
        db.commit()
        hot_lesson = lesson_rows[0]["id"]  # owned by the bench user

    # Events: hot lesson gets hot_events, the rest are spread over all lessons.
    lesson_ids = [r["id"] for r in lesson_rows]
    start = now - timedelta(days=30)
    batch: list[tuple] = []
    written = 0

    def flush():
        nonlocal batch, written
        if not batch:
            return
        if IS_POSTGRES:
            _copy_events(batch)
        else:
            with SessionLocal() as db:
                db.execute(insert(LessonEvent), [
                    dict(lesson_id=b[0], event_type=b[1], node_id=b[2], payload=json.loads(b[3]), occurred_at=b[4])
                    for b in batch])
                db.commit()
        written += len(batch)
        batch = []
        print(f"  events: {written:,}", end="\r", flush=True)

    for i in range(events):
        lid = hot_lesson if i < hot_events else lesson_ids[rng.randrange(len(lesson_ids))]
        # Coarse timestamps (1 s) on purpose: ties exercise the (occurred_at, id) tie-break.
        ts = start + timedelta(seconds=i // 3 if lid == hot_lesson else rng.randint(0, 30 * 86400))
        batch.append((lid, rng.choice(EVENT_TYPES), f"n{rng.randint(0, 3)}", json.dumps({"seq": i}), ts))
        if len(batch) >= 50_000:
            flush()
    flush()
    print()

    if IS_POSTGRES:
        with engine.begin() as conn:
            conn.execute(text("ANALYZE"))
    elapsed = time.perf_counter() - t0
    fixture = {
        "email": BENCH_EMAIL, "password": BENCH_PASSWORD, "hot_lesson_id": hot_lesson,
        # Lessons owned by the bench learner (B6 spreads sockets over these).
        "bench_lessons": [r["id"] for r in lesson_rows[:60]],
        "users": users, "lessons": lessons, "events": events, "hot_events": hot_events,
        "dialect": engine.dialect.name, "seed": seed_value, "seeded_in_sec": round(elapsed, 1),
        "seeded_at": now.isoformat(),
    }
    (ROOT / "bench" / ".fixture.json").write_text(json.dumps(fixture, indent=2))
    return fixture


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--users", type=int, default=200)
    ap.add_argument("--lessons", type=int, default=5000)
    ap.add_argument("--events", type=int, default=1_000_000)
    ap.add_argument("--hot-events", type=int, default=100_000)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--reset", action="store_true", help="DROP and recreate every table first")
    args = ap.parse_args()
    if args.reset:
        from modules.backend.src.db.base import Base
        from modules.backend.src.db import models  # noqa: F401

        Base.metadata.drop_all(engine)
    fx = seed(args.users, args.lessons, args.events, args.hot_events, args.seed)
    print(json.dumps(fx, indent=2))


if __name__ == "__main__":
    main()

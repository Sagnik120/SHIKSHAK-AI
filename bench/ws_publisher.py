"""B6 event source: RATE events/s per lesson, each stamped with a sequence number.

    DATABASE_URL=... python bench/ws_publisher.py --lessons 20 --rate 1 --duration 1900

Events are written exactly like real ones: a lesson_events row + an outbox row
in one transaction (lesson_service.log_event). The API's outbox relay then
publishes them to the stream, so the soak exercises the full
DB -> outbox -> relay -> stream -> WebSocket path, not a shortcut.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SEED_DEFAULT_USERS", "false")

from modules.backend.src.db.base import SessionLocal  # noqa: E402
from modules.backend.src.db.models import Lesson  # noqa: E402
from modules.backend.src.services import lesson_service  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lessons", type=int, default=20)
    ap.add_argument("--rate", type=float, default=1.0, help="events per second per lesson")
    ap.add_argument("--duration", type=float, default=1900, help="seconds (soak + margin)")
    args = ap.parse_args()

    fixture = json.loads((ROOT / "bench" / ".fixture.json").read_text())
    lessons = fixture["bench_lessons"][: args.lessons]
    seq = {lid: 0 for lid in lessons}
    interval = 1.0 / args.rate
    end = time.monotonic() + args.duration
    sent = 0
    next_tick = time.monotonic()
    print(f"Publishing {args.rate}/s to {len(lessons)} lessons for {args.duration:.0f}s")
    while time.monotonic() < end:
        with SessionLocal() as db:
            for lid in lessons:
                lesson = db.get(Lesson, lid)
                lesson_service.log_event(db, lesson, "bench_tick",
                                         payload={"seq": seq[lid], "sent_ms": int(time.time() * 1000)})
                seq[lid] += 1
            db.commit()
        sent += len(lessons)
        next_tick += interval
        time.sleep(max(0.0, next_tick - time.monotonic()))
        if sent % (len(lessons) * 60) == 0:
            print(f"  {sent:,} events published", flush=True)
    print(f"Done: {sent:,} events ({sent // max(1, len(lessons))} per lesson)")


if __name__ == "__main__":
    main()

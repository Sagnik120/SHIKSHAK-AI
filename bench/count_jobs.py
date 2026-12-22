"""B5: duplicates = render jobs actually created - logical requests k6 made.

    python bench/count_jobs.py --node n2 --since 2026-12-22T10:00:00Z --logical 600
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import func, select  # noqa: E402

from modules.backend.src.db.base import SessionLocal  # noqa: E402
from modules.backend.src.db.models import RenderJob  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--node", default="n2")
    ap.add_argument("--since", required=True, help="ISO time the k6 run started")
    ap.add_argument("--logical", type=int, required=True, help="k6 logical_requests count")
    args = ap.parse_args()
    fixture = json.loads((ROOT / "bench" / ".fixture.json").read_text())
    since = datetime.fromisoformat(args.since.replace("Z", "+00:00"))
    with SessionLocal() as db:
        jobs = db.scalar(select(func.count()).select_from(RenderJob).where(
            RenderJob.lesson_id == fixture["hot_lesson_id"], RenderJob.node_id == args.node,
            RenderJob.created_at >= since)) or 0
    print(json.dumps({"logical_requests": args.logical, "jobs_created": jobs,
                      "duplicate_jobs": max(0, jobs - args.logical)}, indent=2))


if __name__ == "__main__":
    main()

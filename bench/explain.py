"""B1 at the database level: OFFSET vs keyset, with and without the composite index.

    DATABASE_URL=postgresql://... python bench/explain.py --depths 1 10 50 200 1000

For each page depth it runs EXPLAIN (ANALYZE, BUFFERS) 5 times per variant and
reports the median execution time and shared buffers touched, then writes
docs/bench/B1_explain.md plus the raw plans. Variants:

  A. OFFSET, no composite index   (the "before")
  B. OFFSET, composite index      (index alone does not fix deep pages)
  C. keyset, composite index      (the "after")

The composite index is dropped for A and ALWAYS recreated afterwards.
PostgreSQL only.
"""
from __future__ import annotations

import argparse
import json
import platform
import re
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import text  # noqa: E402

from modules.backend.src.db.base import IS_POSTGRES, engine  # noqa: E402

LIMIT = 50
RUNS = 5
INDEX_DDL = "CREATE INDEX IF NOT EXISTS ix_lesson_events_keyset ON lesson_events (lesson_id, occurred_at, id)"

OFFSET_SQL = ("SELECT * FROM lesson_events WHERE lesson_id = :lid "
              "ORDER BY occurred_at DESC, id DESC LIMIT :lim OFFSET :off")
KEYSET_SQL = ("SELECT * FROM lesson_events WHERE lesson_id = :lid AND (occurred_at, id) < (:t, :i) "
              "ORDER BY occurred_at DESC, id DESC LIMIT :lim")


def _explain(conn, sql: str, params: dict) -> tuple[float, int, str]:
    rows = conn.execute(text("EXPLAIN (ANALYZE, BUFFERS) " + sql), params).scalars().all()
    plan = "\n".join(rows)
    ms = float(re.search(r"Execution Time: ([\d.]+) ms", plan).group(1))
    # First "Buffers:" line = the top plan node, which includes its children.
    m = re.search(r"Buffers: shared(?: hit=(\d+))?(?: read=(\d+))?", plan)
    buffers = (int(m.group(1) or 0) + int(m.group(2) or 0)) if m else 0
    return ms, buffers, plan


def _measure(conn, sql, params) -> dict:
    _explain(conn, sql, params)  # warm the cache: we compare plans, not disk
    samples = [_explain(conn, sql, params) for _ in range(RUNS)]
    return {"median_ms": round(statistics.median(s[0] for s in samples), 3),
            "buffers": samples[-1][1], "plan": samples[-1][2]}


def main() -> None:
    if not IS_POSTGRES:
        raise SystemExit("explain.py needs PostgreSQL (DATABASE_URL=postgresql://...)")
    ap = argparse.ArgumentParser()
    ap.add_argument("--depths", type=int, nargs="+", default=[1, 10, 50, 200, 1000])
    args = ap.parse_args()
    fixture = json.loads((ROOT / "bench" / ".fixture.json").read_text())
    lid = fixture["hot_lesson_id"]
    out_dir = ROOT / "docs" / "bench"
    (out_dir / "plans").mkdir(parents=True, exist_ok=True)

    results = []
    try:
        with engine.connect() as conn:
            total = conn.execute(text("SELECT count(*) FROM lesson_events WHERE lesson_id = :l"), {"l": lid}).scalar()
            for depth in args.depths:
                off = (depth - 1) * LIMIT
                if off >= total:
                    continue
                anchor = conn.execute(text(
                    "SELECT occurred_at, id FROM lesson_events WHERE lesson_id = :l "
                    "ORDER BY occurred_at DESC, id DESC OFFSET :o LIMIT 1"), {"l": lid, "o": max(0, off - 1)}).one()
                row = {"page": depth, "offset": off}
                conn.execute(text("DROP INDEX IF EXISTS ix_lesson_events_keyset"))
                conn.commit()
                row["A_offset_noindex"] = _measure(conn, OFFSET_SQL, {"lid": lid, "lim": LIMIT, "off": off})
                conn.execute(text(INDEX_DDL))
                conn.execute(text("ANALYZE lesson_events"))
                conn.commit()
                row["B_offset_index"] = _measure(conn, OFFSET_SQL, {"lid": lid, "lim": LIMIT, "off": off})
                row["C_keyset_index"] = _measure(conn, KEYSET_SQL, {"lid": lid, "lim": LIMIT,
                                                                    "t": anchor[0], "i": anchor[1]})
                results.append(row)
                print(f"page {depth:>5}: A {row['A_offset_noindex']['median_ms']:>9} ms | "
                      f"B {row['B_offset_index']['median_ms']:>9} ms | C {row['C_keyset_index']['median_ms']:>7} ms")
            size = conn.execute(text("SELECT pg_size_pretty(pg_relation_size('ix_lesson_events_keyset'))")).scalar()
            version = conn.execute(text("SHOW server_version")).scalar()
    finally:
        with engine.begin() as conn:
            conn.execute(text(INDEX_DDL))  # never leave the schema without its index

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        "# B1 (database level): OFFSET vs keyset pagination",
        "",
        f"Measured {stamp} with `python bench/explain.py` on PostgreSQL {version}, "
        f"{platform.machine()} / {platform.system()}. Dataset: {fixture['events']:,} lesson_events, "
        f"hot lesson with {total:,} events, page size {LIMIT}. Each cell is the median of {RUNS} "
        "warm `EXPLAIN (ANALYZE, BUFFERS)` runs (execution time only; network/ORM excluded).",
        "",
        "| Page | OFFSET | A: OFFSET, no composite index | B: OFFSET + index | C: keyset + index | C buffers |",
        "|---:|---:|---:|---:|---:|---:|",
    ]
    for r in results:
        lines.append(f"| {r['page']} | {r['offset']:,} | {r['A_offset_noindex']['median_ms']} ms | "
                     f"{r['B_offset_index']['median_ms']} ms | {r['C_keyset_index']['median_ms']} ms | "
                     f"{r['C_keyset_index']['buffers']} |")
        for k in ("A_offset_noindex", "B_offset_index", "C_keyset_index"):
            (out_dir / "plans" / f"page{r['page']}_{k}.txt").write_text(r[k]["plan"])
    lines += ["", f"Index size `ix_lesson_events_keyset`: **{size}** (the trade-off: storage + extra work per INSERT).",
              "", "Raw plans: `docs/bench/plans/`."]
    (out_dir / "B1_explain.md").write_text("\n".join(lines) + "\n")
    (out_dir / "B1_explain.json").write_text(json.dumps(
        [{k: (v if not isinstance(v, dict) else {kk: vv for kk, vv in v.items() if kk != "plan"})
          for k, v in r.items()} for r in results], indent=2))
    print(f"\nWrote {out_dir / 'B1_explain.md'}")


if __name__ == "__main__":
    main()

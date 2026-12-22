"""Copy every row from the SQLite database into an (already migrated) Postgres.

    alembic upgrade head                      # with DATABASE_URL=postgres target
    python scripts/migrate_sqlite_to_postgres.py \
        --source sqlite:///data/shikshak.db \
        --target postgresql+psycopg://user:pass@host/db [--dry-run]

Tables are copied parent-first (FK order from the model metadata) in batches;
JSON columns become JSONB, naive timestamps are treated as UTC. The run is one
transaction per table and refuses to write into a non-empty target table, so it
is safe to re-run after a failure (truncate the target first).
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, func, inspect, select  # noqa: E402

from modules.backend.src.db import models  # noqa: E402,F401  (registers tables)
from modules.backend.src.db.base import Base  # noqa: E402


def _fix(value):
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True)
    ap.add_argument("--target", required=True)
    ap.add_argument("--batch", type=int, default=1000)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    src = create_engine(args.source)
    dst = create_engine(args.target.replace("postgres://", "postgresql+psycopg://", 1))
    total = 0
    src_tables = set(inspect(src).get_table_names())
    for table in Base.metadata.sorted_tables:
        if table.name not in src_tables:
            print(f"skip {table.name}: not in source")
            continue
        # An older SQLite file may predate some columns: copy the shared ones.
        src_cols = {c["name"] for c in inspect(src).get_columns(table.name)}
        cols = [c for c in table.columns if c.name in src_cols]
        with src.connect() as s:
            n = s.execute(select(func.count()).select_from(table)).scalar_one()
            with dst.begin() as d:
                existing = d.execute(select(func.count()).select_from(table)).scalar_one()
                if existing:
                    print(f"refuse {table.name}: target already has {existing} rows", file=sys.stderr)
                    return 2
                print(f"{table.name}: {n} rows")
                if args.dry_run or not n:
                    continue
                result = s.execute(select(*cols))
                while rows := result.fetchmany(args.batch):
                    d.execute(table.insert(), [{k: _fix(v) for k, v in r._mapping.items()} for r in rows])
                total += n
    print(f"copied {total} rows" + (" (dry run)" if args.dry_run else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

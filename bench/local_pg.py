"""Run a command against a local embedded PostgreSQL 16 (no Docker needed).

    python bench/local_pg.py python bench/seed.py --events 1000000
    python bench/local_pg.py python bench/explain.py
    python bench/local_pg.py python scripts/run_server.py      # API on real Postgres

Data persists in ~/.shikshak_bench_pgdata between runs (override with
BENCH_PGDATA; delete it to start fresh). It lives outside the repo because
PostgreSQL's unix socket path may not contain spaces and must be short.
Needs `pip install pgserver`. Use Docker/Neon/CI Postgres for anything shared.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    import pgserver  # type: ignore

    data_dir = os.environ.get("BENCH_PGDATA") or str(Path.home() / ".shikshak_bench_pgdata")
    server = pgserver.get_server(data_dir, cleanup_mode="stop")
    env = dict(os.environ, DATABASE_URL=server.get_uri())
    print(f"[local_pg] PostgreSQL ready at {server.get_uri()}", flush=True)
    try:
        return subprocess.call(sys.argv[1:], cwd=ROOT, env=env)
    finally:
        server.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())

"""Run the test suite against a REAL PostgreSQL 16, with no Docker needed.

    python scripts/run_tests_postgres.py                     # backend suite
    python scripts/run_tests_postgres.py modules/backend/tests/integration -k render

Uses an embedded PostgreSQL from the `pgserver` pip package when
TEST_DATABASE_URL is not already set (CI sets it to its service container).
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    args = sys.argv[1:] or ["modules/backend/tests"]
    env = dict(os.environ)
    server = None
    if not env.get("TEST_DATABASE_URL"):
        try:
            import pgserver  # type: ignore
        except ImportError:
            print("pip install pgserver (or set TEST_DATABASE_URL)", file=sys.stderr)
            return 2
        data_dir = tempfile.mkdtemp(prefix="shikshak_pg_")
        server = pgserver.get_server(data_dir, cleanup_mode="delete")
        env["TEST_DATABASE_URL"] = server.get_uri()
        print(f"Embedded PostgreSQL ready ({data_dir})")
    env.setdefault("GEMINI_API_KEY", "")
    try:
        return subprocess.call([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *args], cwd=ROOT, env=env)
    finally:
        if server is not None:
            server.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())

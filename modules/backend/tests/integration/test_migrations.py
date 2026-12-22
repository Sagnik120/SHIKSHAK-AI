"""Alembic migrations against PostgreSQL: upgrade, drift check, downgrade."""
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from modules.backend.src.db.base import DATABASE_URL, IS_POSTGRES

ROOT = Path(__file__).resolve().parents[4]
pytestmark = pytest.mark.skipif(not IS_POSTGRES, reason="needs TEST_DATABASE_URL=postgresql://...")


@pytest.fixture
def scratch_db():
    name = f"mig_{uuid.uuid4().hex[:8]}"
    admin = create_engine(DATABASE_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}"'))
    url = admin.url.set(database=name)
    yield url.render_as_string(hide_password=False)
    with admin.connect() as c:
        c.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    admin.dispose()


def _alembic(url, *args):
    env = dict(os.environ, DATABASE_URL=url)
    return subprocess.run([sys.executable, "-m", "alembic", *args], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=120)


def test_upgrade_matches_models_and_downgrade_is_clean(scratch_db):
    up = _alembic(scratch_db, "upgrade", "head")
    assert up.returncode == 0, up.stderr
    check = _alembic(scratch_db, "check")
    assert check.returncode == 0, check.stdout + check.stderr  # models == migrated schema

    engine = create_engine(scratch_db)
    with engine.connect() as c:
        indexes = {r[0]: r[1] for r in c.execute(text(
            "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'"))}
        jsonb = c.execute(text(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_name = 'lessons' AND column_name = 'plan_json'")).scalar()
        tz = c.execute(text(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_name = 'lesson_events' AND column_name = 'occurred_at'")).scalar()
    engine.dispose()
    assert "WHERE" in indexes["ix_render_jobs_active"]  # partial index
    assert "published_at IS NULL" in indexes["ix_outbox_unpublished"]
    assert "(lesson_id, occurred_at, id)" in indexes["ix_lesson_events_keyset"]
    assert jsonb == "jsonb" and tz == "timestamp with time zone"

    down = _alembic(scratch_db, "downgrade", "base")
    assert down.returncode == 0, down.stderr

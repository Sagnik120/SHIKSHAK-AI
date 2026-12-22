"""Alembic environment: the app's own engine URL and metadata."""
from __future__ import annotations

import os

from alembic import context
from sqlalchemy import create_engine, pool

# Migrations must never auto-create tables or seed users behind Alembic's back.
os.environ.setdefault("SEED_DEFAULT_USERS", "false")

from modules.backend.src.db import models  # noqa: E402,F401  (registers every table)
from modules.backend.src.db.base import DATABASE_URL, Base  # noqa: E402

target_metadata = Base.metadata


def render_item(type_, obj, autogen_context):
    """Render the app's custom types as plain SQLAlchemy/PG types so migration
    files never import application code (which changes over time)."""
    from modules.backend.src.db.base import UTCDateTime

    if type_ == "type" and isinstance(obj, UTCDateTime):
        return "sa.DateTime(timezone=True)"
    if type_ == "type" and obj.__class__.__name__ == "JSON" and getattr(obj, "_variant_mapping", None):
        autogen_context.imports.add("from sqlalchemy.dialects import postgresql")
        return "sa.JSON().with_variant(postgresql.JSONB(), 'postgresql')"
    return False


def run_migrations_offline() -> None:
    context.configure(url=DATABASE_URL, target_metadata=target_metadata, literal_binds=True,
                      compare_type=True, render_item=render_item,
                      render_as_batch=DATABASE_URL.startswith("sqlite"))
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(DATABASE_URL, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True,
                          render_item=render_item, render_as_batch=DATABASE_URL.startswith("sqlite"))
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

"""Database engine (PostgreSQL or SQLite), session factory, and schema bootstrap."""
import logging
import os
from pathlib import Path
from typing import Generator

from datetime import datetime, timezone

from sqlalchemy import DateTime, TypeDecorator, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from modules.backend.src.config import settings


class UTCDateTime(TypeDecorator):
    """A DateTime that always reads back as timezone-aware UTC.

    SQLite has no native timestamp type and drops tzinfo, so values written as
    aware UTC came back naive. Serialised with `.isoformat()` they then carried
    no offset, and browsers read them as local time — making a document uploaded
    seconds ago render as hours old.
    """

    impl = DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect):
        # PostgreSQL has a real timestamptz: store aware UTC there.
        if dialect.name == "postgresql":
            return dialect.type_descriptor(DateTime(timezone=True))
        return dialect.type_descriptor(DateTime())

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if dialect.name == "postgresql":
            return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None:
            # Treat a naive value as UTC; everything here is produced by utcnow().
            return value
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""
    pass


def _normalise_url(raw: str) -> str:
    """Resolve the configured DATABASE_URL into a SQLAlchemy URL.

    * ``sqlite:///relative/path.db`` is resolved against the project root and
      its parent directory created (local development, tests, demo hosts).
    * ``postgres://`` / ``postgresql://`` (as handed out by Neon, Render,
      Supabase, Heroku...) is pinned to the psycopg 3 driver.
    """
    raw = (raw or "").strip()
    if raw.startswith("sqlite:///"):
        rel = raw[len("sqlite:///") :]
        if rel == ":memory:":
            return raw
        path = Path(rel)
        if not path.is_absolute():
            path = settings.project_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{path}"
    for prefix in ("postgres://", "postgresql://", "postgresql+psycopg2://"):
        if raw.startswith(prefix):
            return "postgresql+psycopg://" + raw[len(prefix) :]
    if raw.startswith("postgresql+psycopg://"):
        return raw
    raise ValueError(
        f"Unsupported DATABASE_URL {raw!r}: use sqlite:///path.db or postgresql://user:pass@host/db"
    )


DATABASE_URL = _normalise_url(settings.database_url)
IS_SQLITE = DATABASE_URL.startswith("sqlite")
IS_POSTGRES = DATABASE_URL.startswith("postgresql")
# Kept for scripts that still want the SQLite file path (None on Postgres).
DB_PATH = Path(DATABASE_URL[len("sqlite:///") :]) if IS_SQLITE else None


def _engine_kwargs() -> dict:
    if IS_SQLITE:
        return {"connect_args": {"check_same_thread": False, "timeout": 30}}
    # One pool per API process. pool_size + max_overflow must stay below the
    # server's max_connections divided by the replica + worker count
    # (Neon free tier: ~100 via the pooler).
    return {
        "pool_size": int(os.getenv("DB_POOL_SIZE", "10")),
        "max_overflow": int(os.getenv("DB_MAX_OVERFLOW", "10")),
        "pool_recycle": 1800,
        "connect_args": {"application_name": os.getenv("DB_APP_NAME", "shikshak-api")},
    }


engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    echo=settings.sql_echo,
    **_engine_kwargs(),
)


if IS_SQLITE:

    @event.listens_for(engine, "connect")
    def _configure_sqlite(dbapi_connection, _connection_record):
        """Enable WAL + foreign keys on every new connection.

        WAL lets the WebSocket teaching loop write progress while dashboard
        reads happen concurrently, instead of hitting 'database is locked'.
        """
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()


SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a request-scoped database session."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _add_missing_columns() -> None:
    """Add columns that exist on the models but not yet in an older database file.

    create_all() only creates missing *tables*, so a schema addition left every
    existing install querying a column SQLite did not have.
    """
    from sqlalchemy import text

    if not IS_SQLITE:
        return  # PostgreSQL schemas are owned by Alembic migrations.
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            existing = {
                row[1]
                for row in conn.execute(text(f"PRAGMA table_info('{table.name}')"))
            }
            if not existing:
                continue  # create_all() will make the whole table
            for column in table.columns:
                if column.name in existing or column.primary_key:
                    continue
                if not (column.nullable or column.server_default is not None):
                    continue  # needs a real migration, not a silent ALTER
                ddl = column.type.compile(dialect=engine.dialect)
                conn.execute(
                    text(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {ddl}')
                )
                logging.getLogger(__name__).info(
                    "Added missing column %s.%s", table.name, column.name
                )


def _seed_default_users() -> None:
    """Ensure standard demo/test accounts exist with verified status across ephemeral container deploys."""
    if not settings.seed_default_users:
        return
    try:
        from modules.backend.src.db.models import User
        from modules.backend.src.security import hash_password
        from sqlalchemy import select

        with SessionLocal() as db:
            seed_accounts = [
                {
                    "email": "demo@shikshak.ai",
                    "full_name": "Demo Student",
                    "password": settings.default_demo_password,
                    "role": "student",
                },
                {
                    "email": "teacher@shikshak.ai",
                    "full_name": "Demo Teacher",
                    "password": settings.default_demo_password,
                    "role": "teacher",
                },
                {
                    "email": "admin@shikshak.ai",
                    "full_name": "Demo Admin",
                    "password": settings.default_demo_password,
                    "role": "admin",
                },
            ]
            seeded = 0
            for acc in seed_accounts:
                existing = db.scalars(select(User).where(User.email == acc["email"])).first()
                if not existing:
                    user = User(
                        email=acc["email"],
                        password_hash=hash_password(acc["password"]),
                        full_name=acc["full_name"],
                        is_verified=True,
                        is_active=True,
                        role=acc["role"],
                    )
                    db.add(user)
                    seeded += 1
            if seeded > 0:
                db.commit()
                logging.getLogger(__name__).info("Seeded %d verified persistent user(s)", seeded)
    except Exception as exc:
        logging.getLogger(__name__).warning("User auto-seed encountered error: %s", exc)


def init_db() -> None:
    """Create all tables and patch in new nullable columns. Safe to call repeatedly."""
    from modules.backend.src.db import models  # noqa: F401  (registers mappers)

    if IS_POSTGRES and os.getenv("DB_AUTO_CREATE", "true").strip().lower() in ("0", "false", "no"):
        # Production Postgres: `alembic upgrade head` owns the schema.
        pass
    else:
        Base.metadata.create_all(bind=engine)
        _add_missing_columns()
    _seed_default_users()


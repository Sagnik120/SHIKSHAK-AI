# ADR-0001: PostgreSQL + Alembic in production, SQLite for dev and tests

**Context.** The app shipped on SQLite. A single writer serialises every write,
the file is wiped by ephemeral PaaS disks, and two API replicas cannot share it.

**Decision.** PostgreSQL 16 is the production database. Alembic owns the schema
(`DB_AUTO_CREATE=false` in production). The same SQLAlchemy models stay
portable: JSON becomes JSONB on Postgres, and a `UTCDateTime` decorator maps to
timestamptz. SQLite stays the zero-setup default for local dev and the fast
test lane.

**Consequences.**
+ Row-level locking (`SKIP LOCKED`), partial indexes, JSONB, real concurrency.
+ The whole backend suite runs on both engines (CI job `backend-postgres`).
− Two dialects to keep compatible. Dialect-specific code is isolated behind
  `IS_POSTGRES` (claim query, relay lock).
− Migrations are now part of every schema change. `alembic check` in CI
  enforces it.

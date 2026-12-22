# Architecture Decision Records

| # | Decision | Status |
|---|---|---|
| [0001](0001-postgres-with-sqlite-fallback.md) | PostgreSQL + Alembic in production, SQLite kept for dev/tests | Accepted |
| [0002](0002-postgres-job-queue.md) | Render queue in Postgres (`SKIP LOCKED`), not a message broker | Accepted |
| [0003](0003-transactional-outbox-redis-streams.md) | Transactional outbox → Redis Streams for lesson events | Accepted |
| [0004](0004-keyset-pagination.md) | Keyset pagination for event history | Accepted |
| [0005](0005-idempotency-keys.md) | Idempotency-Key on work-creating POSTs | Accepted |
| [0006](0006-no-langgraph-checkpointer.md) | No LangGraph checkpointer; lesson state persisted per transition | Accepted |
| [0007](0007-versioned-cache-keys.md) | Versioned cache keys + single-flight for RAG retrieval | Accepted |

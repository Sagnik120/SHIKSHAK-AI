# ADR-0005: Idempotency keys on work-creating POSTs

**Context.** Mobile networks time out after the server commits. Retrying
`POST /renders` must not start a second render, and retrying a practice answer
must not grade it twice.

**Decision.** `Idempotency-Key` header (required for renders). Rows are keyed
`(user_id, key)` with a request hash, status and the stored response. Same key
and same body returns the stored response (`Idempotent-Replayed: true`). A
different body returns 422. A key still in flight returns 409. A 5xx releases
the key. Keys expire after `IDEMPOTENCY_TTL_HOURS`.

**Consequences.** The PK turns races into DB conflicts (tested with 50 parallel
duplicates, which yields exactly one job). The idempotency write uses the
request's own session; using a second one deadlocked the pool under load.

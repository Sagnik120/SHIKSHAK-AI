# Shikshak AI: system design

This document covers the production data plane added on top of the AI tutor:
Postgres, the durable render queue, the event stream, caching, idempotency and
observability. The AI pipeline (planner, RAG, FSM teaching loop, avatar/voice)
is described in the README and the module docs.

Decisions are recorded as ADRs in [docs/adr/](docs/adr/). Measured numbers
are in [docs/proof/BENCHMARK_RESULTS.md](docs/proof/BENCHMARK_RESULTS.md); how to
reproduce them is in [docs/BENCHMARKS.md](docs/BENCHMARKS.md).

**Live deployment:** frontend on Vercel, API on Render (free instance), Neon
PostgreSQL, Upstash Redis. CI (GitHub Actions) gates every pull request.

**Goals:** a render never runs twice or gets lost, events are never missed across
reconnects, a hot query cannot stampede the database, and the API stays up when
Redis is down. **Non-goals:** multi-region, exactly-once delivery, a message broker
(see §11).

---

## 1. Architecture

![Production architecture](docs/images/diagrams/architecture.png)

The same layout as text:

```
                ┌──────────── Next.js 16 (FRONTEND) ────────────┐
                │ typed client (openapi-typescript)             │
                │ resumable events WS (backoff+jitter, last_id) │
                └───────────────┬───────────────────────────────┘
                                │ HTTPS / WSS
                          ┌─────▼─────┐
                          │   nginx   │ least_conn, WS upgrade, X-Request-ID
                          └──┬─────┬──┘
                    ┌────────▼┐   ┌▼────────┐
                    │ API #1  │   │ API #2  │  FastAPI, stateless
                    └─┬──┬──┬─┘   └─┬──┬──┬─┘
          SQL (pool)  │  │  │ XADD/XREAD │  │  token bucket / cache
     ┌────────────────▼┐ │ ┌▼────────────▼┐ │
     │  PostgreSQL 16  │ │ │    Redis 7   │◄┘
     │ lessons, events │ │ │ streams      │
     │ render_jobs     │ │ │ cache (vN)   │
     │ outbox, idem.   │ │ │ rate buckets │
     └───────▲─────────┘ │ └──────▲───────┘
             │ SKIP LOCKED claim     │ relay publishes
     ┌───────┴───────────────────────┴──┐
     │ render worker(s) + outbox relay  │  leases, heartbeats, fencing,
     │ TTS → visuals → avatar → compose │  stage checkpoints, retry/DLQ
     └──────────────────────────────────┘
                 ▲
     Prometheus /metrics ──► Grafana dashboard (deploy/grafana)
```

Every external dependency has a local fallback, so the app still runs as a
single process on SQLite with no Redis (dev, tests, free-tier hosting):

| Concern | Production | Single-process fallback |
|---|---|---|
| Database | PostgreSQL + Alembic | SQLite (WAL) + `create_all` |
| Event stream | Redis Streams | in-memory stream bus, same ids/semantics |
| Cache | Redis, versioned keys | bounded in-process LRU |
| Rate limiting | Redis Lua token bucket | in-process token bucket |
| Render queue | `render_jobs` + `FOR UPDATE SKIP LOCKED` | same table, compare-and-set claim |

## 2. Data model and query paths

* **JSONB on Postgres** (`JSON().with_variant(JSONB())`), timestamptz via a
  `UTCDateTime` type decorator, the same models on SQLite.
* **Alembic** owns the Postgres schema (`alembic/versions/…_baseline_schema.py`).
  CI runs `upgrade → check → downgrade base → upgrade`, so a model change
  without a migration fails the build.
* **Indexes built for real query paths:**
  * `ix_lesson_events_keyset (lesson_id, occurred_at, id)` serves the event
    history keyset page `WHERE lesson_id=? AND (occurred_at,id) > (?,?) ORDER BY occurred_at,id LIMIT n`.
  * `ix_render_jobs_active` is a *partial* index (`status IN ('queued','running')`),
    so the claim query only scans live jobs, however large the history gets.
  * `ix_outbox_unpublished` is partial (`published_at IS NULL`) and gives the relay
    the same property.
* **Keyset pagination** (diagram: [keyset_vs_offset](docs/images/diagrams/keyset_vs_offset.png)) with opaque base64 cursors (`core/pagination.py`). OFFSET
  is still served on the old endpoint shape, marked deprecated.
* **N+1 removal:** the lesson list and admin learner detail load nodes,
  reports and escalations in batched `IN (…)` queries (`lesson_summaries`).
  A test asserts the query count stays the same whatever the number of lessons.
  `LESSON_LIST_STRATEGY=naive` turns the old path back on for benchmark B2.

## 3. API contract

* Everything is under `/api/v1`. Errors use one envelope:
  `{"error": {"code", "message", "request_id", "details"}, "detail": message}`.
  `detail` is kept for older clients.
* `X-Request-ID` is accepted (if well-formed) or generated, echoed on every
  response, and written into log records through a ContextVar filter.
* The OpenAPI spec is committed at `docs/api/openapi.json`.
  `scripts/openapi_contract.py check` fails CI on breaking changes (removed
  path or method, new required parameter or field, changed type). The frontend
  generates `src/core/api-types.ts` from it, and CI fails if that file is stale.

## 4. Idempotency (`core/idempotency.py`)

![Idempotency flow](docs/images/diagrams/idempotency_flow.png)

Stripe-style `Idempotency-Key` on POSTs that create work (render requests,
practice answers):

1. `INSERT (user_id, key, request_hash, status='in_progress')`. The PK makes
   concurrent duplicates collide in the database instead of racing in Python.
2. Same key with a different body gives `422 IDEMPOTENCY_KEY_REUSED`. Same key
   still in progress gives `409 IDEMPOTENCY_IN_PROGRESS`.
3. On completion the status and body are stored. A replay returns them with
   `Idempotent-Replayed: true`.
4. 4xx responses are stored (deterministic). 5xx responses release the key so
   the client can retry. A stale `in_progress` row (crashed request, older
   than 60 s) can be taken over.
5. It uses the request's own DB session. An earlier version opened a second
   one, which deadlocked the pool under 50 parallel duplicates. The test that
   caught it is still in the suite.

## 5. Durable render queue (`workers/render_queue.py`)

![Render job lifecycle](docs/images/diagrams/render_job_state_machine.png)

The avatar video render (TTS → slide visuals → talking head → ffmpeg compose)
used to run inside the request or WebSocket handler. It is now a job.

* **Enqueue** writes the `render_jobs` row and an outbox `render_queued` event
  in one transaction, then returns `202` with the job id.
* **Claim:** `SELECT … WHERE status='queued' AND run_after<=now() ORDER BY run_after
  FOR UPDATE SKIP LOCKED LIMIT 1` on Postgres, compare-and-set on SQLite. The
  claim sets `lease_owner` and `lease_expires_at`.
* **Heartbeat** thread extends the lease. A worker that dies stops
  heartbeating, the lease expires, and another worker reclaims the job.
* **Fencing:** every state write is `UPDATE … WHERE id=? AND lease_owner=?`, so
  a paused "zombie" worker that wakes after losing its lease cannot overwrite
  the new owner's result.
* **Stage checkpoints:** `result.stages` records finished stages and their
  artifacts. A retry resumes after the last good stage and does not
  re-synthesise audio.
* **Retries:** equal-jitter exponential backoff
  (`base·2^n/2 + rand(0, base·2^n/2)`, capped). After `max_attempts` the job
  goes to `status='dead'`: the dead-letter queue, listed and requeued at
  `/admin/renders?status=dead`.
* **Graceful degradation:** if the avatar stage times out or fails, the job
  completes as `slides_only` with `degraded=true`, so the learner still gets
  narrated slides instead of an error.
* **Graceful shutdown:** a worker that is stopping hands back a job it just
  claimed (`release`, no attempt spent) instead of half-running it.
* **Progress** events (`render_progress`, percent and stage) go on the event
  stream as ephemeral messages. Terminal events go through the outbox.

## 6. Events: transactional outbox and resumable WebSocket

![Outbox to WebSocket](docs/images/diagrams/outbox_events_flow.png)

* `lesson_service.log_event` and the render queue write an `outbox_events` row
  **in the same transaction** as the state change (no dual write).
* The relay claims unpublished rows (`FOR UPDATE SKIP LOCKED`), `XADD`s them to
  `lesson:{id}:events` (`MAXLEN ~ EVENT_STREAM_MAXLEN`), and marks them
  published. Delivery is at least once. Every message carries `outbox_id`
  so clients can de-duplicate.
* `WS /api/v1/ws/lessons/{id}/events?token=…&last_id=…`:
  * `welcome`, then a replay of everything after `last_id`, then live tail.
  * If `last_id` is older than the trimmed stream, the server sends
    `resync_required` and the client refetches via REST (keyset pages).
  * App-level `ping`/`pong`. Idle sockets close with 4008.
  * `auth_expiring` before the JWT expires. The client sends
    `{"type":"auth","token":…}` in-band, so a long lesson survives token
    rotation. Expiry closes with 4001, a foreign lesson with 4003.
* Frontend client `FRONTEND/src/core/events.ts`: full-jitter exponential
  reconnect, resume from the last id, de-duplication by `outbox_id`, token refresh.

## 7. Caching (`core/cache.py`, `integrations/rag_cache.py`)

* Cache-aside, Redis first, falling back to an in-process LRU.
* **Versioned keys** `rag:{doc}:v{global}.{doc_version}:{sha256(query+params)}`.
  A document re-upload bumps `doc_version`, so old entries are never read
  again. No `KEYS`/`SCAN` delete storms.
* **Single-flight:** on a miss, one caller computes under a short `SET NX PX`
  lock and the others wait briefly and then read. This prevents a stampede on
  a hot query.
* Retrieval parameters (thresholds, k, reranker) are part of the hash, so a
  config change cannot serve stale results.

## 8. Rate limiting and auth

* Token bucket (atomic Lua on Redis) per user on LLM-backed endpoints (plan,
  practice generation, skill concepts). Returns `429 RATE_LIMITED` with
  `Retry-After`. This protects the free-tier Gemini quota.
* Outbound, every Gemini call (teaching, guardrail judge, evaluation; retries
  included) takes a slot from a rolling 61-second window stored in a shared
  file under a file lock (`modules/mlops/src/rate_limit.py`). At most **10
  calls per minute across all processes**, a ceiling fixed in code, below the
  free tier's 15. A caller that cannot get a slot in time is served by the
  offline teacher, so the quota is never exceeded and nothing is billed.
* Guardrails run as a cascade (rules → semantic classifier → LLM judge); the
  rules layer is deterministic and decides alone on a hit, so most attacks
  never cost a model call. Measured in `modules/evaluation` (see
  [AI evaluation](docs/proof/AI_EVALUATION.md)).
* Access tokens last 15 min. Refresh tokens rotate on every use. If a
  refresh token is used twice, every session for that user is revoked
  (theft detection). The refresh token is also set as an `httpOnly`, `SameSite`
  cookie scoped to `/api/v1/auth`. The body form is kept for mobile.

## 9. Observability

* `/metrics` (Prometheus): request count and latency by **route template** (not
  raw path, so cardinality stays bounded), in-flight requests, cache
  hits/misses/errors, render outcomes, stage durations, queue wait, WS
  connections, outbox backlog, idempotent replays, rate-limit rejections.
* `/healthz` checks the process is up (liveness). `/readyz` requires the DB and
  only *reports* Redis, because Redis is optional and must not take the API out
  of the load balancer.
* Grafana dashboard provisioned from `deploy/grafana/dashboards/shikshak.json`
  (part of `docker-compose.prod.yml`).

## 10. Failure-mode table

![Failure modes](docs/images/diagrams/failure_modes.png)

| Failure | Detection | Behaviour | Proven by |
|---|---|---|---|
| Worker crashes mid-render | lease expires (no heartbeat) | another worker reclaims; resumes at last checkpointed stage | `tests/fault/test_fault_injection.py` (SIGKILL a real worker process) |
| Paused worker wakes after losing lease | fenced `UPDATE … AND lease_owner=?` matches 0 rows | stale write discarded | `test_render_queue.py::test_a_worker_that_lost_its_lease_cannot_overwrite_the_new_owner` |
| Avatar model slow / down | stage timeout / exception | job completes `degraded=true`, slides-only video | `test_render_queue.py` degradation tests |
| Job keeps failing | `attempts >= max_attempts` | moves to `dead` (DLQ), admin can requeue | `test_render_queue.py` DLQ tests |
| Client retries a POST (timeout, double click) | `Idempotency-Key` PK | same response replayed; no duplicate job | `test_idempotency.py` (50 parallel duplicates) |
| Response lost after commit | chaos middleware drops responses | client retry with same key returns the original result | k6 B5 (`bench/k6/b5_retries.js`) with `CHAOS_DROP_RESPONSE_RATE=0.05` |
| WebSocket drops | client `onclose` | reconnect with jitter, `last_id` replay, dedupe | `test_outbox_and_events.py`, `fault/…zero_missed_events_across_repeated_forced_reconnects` |
| Client offline longer than stream retention | `last_id` < oldest id | `resync_required` → REST refetch | `test_outbox_and_events.py` |
| Crash between DB write and publish | outbox row stays unpublished | relay publishes on next tick | outbox relay tests |
| Redis down | fail-fast client + circuit breaker | cache → local LRU, bus → memory, limiter → local; API stays up, `/readyz` still 200 | `fault/test_fault_injection.py::test_api_degrades_but_keeps_serving_when_redis_is_down` |
| Thundering herd on hot query | single-flight lock | one computation, others read the result | `test_rag_cache.py` |
| LLM quota abuse | token bucket | 429 + `Retry-After` | `test_api_contract.py` |
| Refresh token stolen and replayed | reuse of a rotated token | all sessions revoked | `test_auth_api.py` |
| Schema drift | `alembic check` in CI | build fails | CI `backend-postgres` |
| Breaking API change | `openapi_contract.py check` | build fails | `test_openapi_contract.py` + CI |

## 11. Trade-offs and what's not done

* The queue lives in Postgres, not a broker. That gives one transactional
  store, an exactly-once enqueue with the outbox, and no extra infrastructure on
  free tiers. A broker (SQS/RabbitMQ) would make sense past roughly hundreds
  of jobs per second ([ADR-0002](docs/adr/0002-postgres-job-queue.md)).
* Outbox delivery is at least once, not exactly once. Consumers de-duplicate
  by `outbox_id`.
* The keyset index costs 74 MB per 1M events plus write amplification.
  Accepted because it makes deep pages O(page) instead of O(offset).
* LangGraph checkpointer: not adopted
  ([ADR-0006](docs/adr/0006-no-langgraph-checkpointer.md)).
* OpenTelemetry tracing is not wired. Request ids plus Prometheus cover
  current needs. OTel is the next step if the worker fleet grows.

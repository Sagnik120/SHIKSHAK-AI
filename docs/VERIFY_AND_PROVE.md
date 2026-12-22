# Verify it works, and collect proof

Each section has a command, what you should see, and the artifact to keep
(a screenshot, a file, or a CI link) for your resume, portfolio or interview.
Everything here is offline and free.

```bash
cd SHIKSHAK-AI && source .venv/bin/activate
export GEMINI_API_KEY=""        # never needed for any of this
```

---

## 1. Tests: the base proof

| Command | Expect | Keep |
|---|---|---|
| `pytest -q` | about 790 passed, 1 skipped (the migration test needs PG) | screenshot of the summary line |
| `python scripts/run_tests_postgres.py` | backend suite passes on **PostgreSQL 16** (banner prints the dialect) | screenshot |
| `pytest -q modules/backend/tests/fault` | SIGKILL'd worker, Redis outage, forced reconnects all pass | screenshot |
| GitHub Actions | 3 green jobs: sqlite, postgres, frontend | link to the run |

Interview line: "The backend suite runs on SQLite and real Postgres in CI,
plus fault-injection tests that SIGKILL a worker mid-render."

## 2. Migrations

```bash
python bench/local_pg.py sh -c 'alembic upgrade head && alembic check && alembic downgrade base && alembic upgrade head'
```
Expect `No new upgrade operations detected.` Keep the screenshot.

## 3. API contract and error envelope

```bash
python scripts/run_server.py &          # http://localhost:8000
curl -s -H 'X-Request-ID: demo-123' localhost:8000/api/v1/lessons/nope -i | head -20
```
Expect a `401`/`404` with `{"error":{"code":…,"request_id":"demo-123"…}}` and
the `X-Request-ID: demo-123` header echoed.

```bash
python scripts/openapi_contract.py check     # "no breaking changes"
```
To show it working, temporarily delete a field from a response schema and
re-run: it prints the breaking change and exits 1. Screenshot that, then revert.

## 4. Idempotency (no duplicate renders)

Log in (from the UI or `/api/v1/auth/login`), take a lesson id and node id, then:
```bash
for i in 1 2 3; do
  curl -s -X POST localhost:8000/api/v1/lessons/$L/nodes/$N/renders \
    -H "Authorization: Bearer $T" -H 'Idempotency-Key: demo-key-1' -i | grep -E 'HTTP|Idempotent|job_id'
done
```
Expect the **same `job_id`** three times, and `Idempotent-Replayed: true` on 2 and 3.

## 5. Durable render queue, crash recovery and DLQ

* `GET /api/v1/renders/{job_id}` shows `status`, `stage`, `progress_pct`, `attempts`.
* Crash demo: run a separate worker with
  `python -m modules.backend.src.workers.render_worker` and the API with
  `RENDER_WORKER_INPROCESS=false`. Request a render, `kill -9` the worker
  mid-job, and start it again. After the lease expires (`RENDER_LEASE_SEC`) the
  job finishes with `attempts=2` and one video.
* Admin DLQ: `GET /api/v1/admin/renders?status=dead` and
  `POST /api/v1/admin/renders/{id}/requeue`.

## 6. Resumable events WebSocket

```bash
pip install websockets
python - <<'EOF'
import asyncio, json, websockets
URL = "ws://localhost:8000/api/v1/ws/lessons/<LESSON>/events?token=<ACCESS>"
async def main():
    async with websockets.connect(URL) as ws:
        for _ in range(5): print(json.loads(await ws.recv()))
asyncio.run(main())
EOF
```
Expect `welcome`, then `event` messages as you use the lesson. Reconnect with
`&last_id=<an earlier id>` and the missed events are replayed first.

## 7. Redis outage does not take the API down

With `REDIS_URL` pointing at a local `redis-server`: stop Redis, then
`curl localhost:8000/readyz` returns 200 with
`{"checks":{"database":"ok","redis":"unavailable"}}`, and lessons still load.
Screenshot both.

## 8. Metrics and dashboard

* `curl -s localhost:8000/metrics | grep -E 'http_request_duration_seconds_bucket|cache_hits_total|render_jobs_total' | head`
  shows route **templates** (`/api/v1/lessons/{lesson_id}`), not raw ids.
* `docker compose -f docker-compose.prod.yml up --build`, use the app for a
  minute, then open Grafana at http://localhost:3001 → "Shikshak AI". Screenshot
  the p95-by-route, cache-hit-ratio and render-outcomes panels. This is the
  best single visual proof.

## 9. Benchmarks

Follow [BENCHMARKS.md](BENCHMARKS.md). Already measured (keep the files):
`docs/bench/B1_explain.md` (+ raw plans) and `bench/results/B3_rag_cache.json`.
Run B4–B6 with k6 and paste the medians in.

## 10. Frontend

```bash
cd FRONTEND && pnpm gen:api && pnpm typecheck && pnpm lint && pnpm build
```
The typed client is generated from the committed OpenAPI spec. CI fails if
it is stale.

Optional E2E (free, local browser):
`pip install playwright && playwright install chromium && python scripts/e2e_next_frontend.py`.

---

## Resume bullets (numbers measured in docs/proof/BENCHMARK_RESULTS.md)

* Migrated a FastAPI + LangGraph AI-tutor backend from SQLite to **PostgreSQL 16 +
  Alembic** (JSONB, partial and composite indexes; migrations checked in CI).
  Keyset pagination cut deep-page p95 from **21.8 ms to 3.6 ms** on 1M rows (OFFSET
  collapsed at 2× load), and removing N+1 loading cut dashboard p95 **51.9 → 10.7 ms**.
* Replaced in-request video rendering with a **durable Postgres job queue**
  (`SKIP LOCKED` claims, leases, heartbeats, fenced writes, stage checkpoints,
  jittered retries, DLQ, graceful degradation), proven by a test that
  SIGKILLs a worker mid-render.
* Built **exactly-once-effect APIs** with Idempotency-Keys (50 parallel
  duplicates → 1 job; 29 → 0 duplicate jobs under 5% injected response loss) and a **transactional outbox → Redis Streams** WebSocket
  with `last_id` resume (0 missed events across 2,630 forced reconnects).
* Added Redis cache-aside with versioned keys and single-flight (43%
  retrieval work saved), Lua token-bucket rate limiting, refresh-token
  rotation with reuse detection, Prometheus/Grafana metrics, an OpenAPI
  breaking-change gate and a generated TypeScript client.

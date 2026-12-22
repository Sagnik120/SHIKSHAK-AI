# Benchmark results (measured)

**Environment:** Apple M5, 16 GB RAM, macOS (arm64). PostgreSQL 16.2 (embedded via `pgserver`,
same machine). k6 v2.4.0. API = FastAPI via `scripts/run_server.py`. Dataset: **1,000,000**
synthetic lesson events (hot lesson: 100,199 events), seeded by `bench/seed.py`.
k6 uses an **open-model** constant arrival rate (no coordinated omission). The main
comparisons are **3 runs × 60 s, median reported**, with 20 s cool-downs. Raw data: [data/](data/).

Local numbers isolate the effect of each change. Free cloud tiers add internet
latency and throttling that would hide it. Cloud proof (live `/readyz`, Grafana)
is collected separately.

---

## Headline numbers

| # | What changed | Before | After | Gain |
|---|---|---:|---:|---:|
| B1 | Deep-page event history (page 1500, 100 req/s): OFFSET → **keyset** | p95 **21.8 ms** | p95 **3.6 ms** | **6× lower p95** |
| B1 | Same, at 200 req/s | OFFSET **collapsed**: 55% errors, 11,633 requests dropped, p95 60 s | keyset p95 **3.0 ms**, 0 errors | survives 2× load |
| B1 | DB execution time, page 1999 (`EXPLAIN ANALYZE`) | 21.5 ms | **0.039 ms** | **550×** |
| B2 | Lesson list (30 req/s): N+1 → **batched** loading | p95 **51.9 ms**, p99 188 ms | p95 **10.7 ms**, p99 30.9 ms | **4.9× lower p95**, 6× lower p99 |
| B3 | RAG retrieval with versioned cache (40% repeated questions) | 400 retrievals, repeat p95 1.30 ms | 228 retrievals, repeat p95 0.025 ms | **43% retrieval work saved** |
| B4 | Learner wait for a render (sync → **durable queue**, 20 req/s) | 0.95 s blocking (offline lite pipeline) | **13 ms** p95 to `202 Accepted` | **~73× faster** response; real renders take longer, so the gap grows |
| B5 | 5% of responses dropped after commit, clients retry | **29 duplicate** render jobs / 601 requests (4.8%) | **0 duplicates** / 600 (22 retries absorbed) | **exactly-once effect** |
| B6 | WebSocket soak: 200 sockets, 20 lessons, forced reconnect every ~45 s, 10 min | n/a | **0 missed events** across **2,630 reconnects**, 121,317 events delivered, delivery p95 **165 ms** | zero loss |

## Detail tables

**B1: pagination at page 1500 (`bench/k6/b1_events_pagination.js`)**

| Variant | Rate | Runs | p50 | p95 | p99 | Errors |
|---|---:|---:|---:|---:|---:|---:|
| OFFSET | 100/s | 3 | 18.7 ms | 21.8 ms | 38.3 ms | 0% |
| **Keyset** | 100/s | 3 | **3.0 ms** | **3.6 ms** | **4.4 ms** | 0% |
| OFFSET | 200/s | 1 (stress) | 30.2 s | 60.0 s | 60.0 s | 55% + 11,633 dropped |
| **Keyset** | 200/s | 1 (stress) | **2.3 ms** | **3.0 ms** | 45 ms | 0% |

At 200 req/s, OFFSET requests pile up faster than Postgres can serve them, until the
connection pool times out. Keyset does constant work per page, so it stays flat.

**B2: lesson list (`bench/k6/b2_lessons_list.js`, `LESSON_LIST_STRATEGY` toggle)**

| Variant | Rate | Runs | p50 | p95 | p99 | Errors |
|---|---:|---:|---:|---:|---:|---:|
| N+1 (naive) | 30/s | 3 | 20.1 ms | 51.9 ms | 188.0 ms | 0% |
| **Batched** | 30/s | 3 | **9.7 ms** | **10.7 ms** | **30.9 ms** | 0% |

The batched version issues a constant number of SQL queries per request, whatever
the number of lessons (asserted in `test_pagination_and_queries.py`).

**B4: render request (`bench/render_sync_bench.py` vs `bench/k6/b4_render_request.js`)**

| Variant | Measure | Value |
|---|---|---:|
| Synchronous render (before) | median of 5 full TTS → visuals → compose runs (offline TTS) | 0.95 s |
| **Durable queue** (after) | k6 p50 / p95 / p99 of `POST /renders` → 202, 3 runs | **10.7 / 13.0 / 14.7 ms** |

**B5: retries under response loss (`bench/k6/b5_retries.js`, `CHAOS_DROP_RESPONSE_RATE=0.05`)**

| Mode | Logical requests | Responses lost (client retries) | Jobs created | Duplicates |
|---|---:|---:|---:|---:|
| New key per retry (no idempotency) | 601 | 29 | 630 | **29** |
| **Same Idempotency-Key per retry** | 600 | 22 | 600 | **0** |

**B6: WebSocket soak (`bench/k6/b6_ws_soak.js` + `bench/ws_publisher.py`)**

| Metric | Value |
|---|---:|
| Sockets / lessons / duration | 200 / 20 / 10 min |
| Forced reconnects | 2,630 |
| Events received | 121,317 |
| **Missed events** | **0** |
| Duplicate events | 0 |
| Delivery lag p50 / p95 / p99 | 92 / 165 / 288 ms |
| WS connect p95 | 101 ms |

Path tested: DB transaction (event + outbox row) → outbox relay → stream → WebSocket
→ client resume with `last_id`.

**B3:** see [data/B3_rag_cache.json](data/B3_rag_cache.json) (lexical backend, in-process cache).

## Cloud deployment profile (512 MB)

Measured locally on PostgreSQL with the Render settings (`requirements-lite.txt`,
`EMBEDDING_BACKEND=lexical`, `VIDEO_MODE=lite`): **115 MB idle, 187 MB peak** during a real
lesson (sign-up → upload → plan → live classroom → video rendered in ~7 s). The full ML
profile peaks at about 3.8 GB.

## Caveats (state these if asked)

* Single machine: the load generator, API and DB share the CPU. Absolute numbers would differ on
  servers; the before/after ratios are the point.
* The 200 req/s stress rows are a single run each. Every other row is a median of 3.
* B4 "before" uses the offline lite pipeline (fastest possible synchronous render).
  With edge-TTS and the avatar the synchronous wait is several seconds or more, so the real gap is bigger.
* B6 is a 10-minute soak; the script supports 30 min (`-e DURATION=30m`).

## Resume-ready lines (numbers from this file)

* Keyset pagination on a 1M-row event log: deep-page p95 **21.8 → 3.6 ms**; at 2× load OFFSET
  collapsed (55% errors) while keyset held **3.0 ms p95**.
* Removed N+1 queries from the dashboard list: p95 **51.9 → 10.7 ms** (p99 188 → 31 ms).
* Moved video rendering to a durable Postgres job queue: request p95 **13 ms** (202 + job id)
  instead of blocking the request on the full render.
* Idempotency keys under 5% injected response loss: **29 → 0** duplicate jobs.
* Outbox → stream → resumable WebSocket: **0 missed events** across **2,630 forced reconnects**
  (200 sockets, 121k events, p95 delivery 165 ms).
* Same codebase on a 512 MB free instance at **187 MB peak** (vs about 3.8 GB with the full ML profile).

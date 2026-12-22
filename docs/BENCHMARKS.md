# Benchmarks

> **Measured results for all six experiments (k6, 3-run medians): [proof/BENCHMARK_RESULTS.md](proof/BENCHMARK_RESULTS.md).** This page covers how to reproduce them.

![Before and after](images/diagrams/benchmarks.png)

Six experiments, each with a before/after variant. Every number below came
from a run on this repo. Rows marked *to run* are not measured yet: run them
with the commands given and paste the medians in. Do not put a number on a
resume that is not in this file with its setup.

**Rules**

* k6 numbers: open-model arrival rate (no coordinated omission), 3 runs per
  variant, report the **median** run, with a 20 s cool-down between runs
  (`bench/run_bench.sh` enforces this).
* Always state the machine, dataset size and concurrency next to the number.
* The quick Python `bench/http_smoke.py` is a closed loop. It under-states
  tail latency and is only a sanity check.

Machine for the measured rows: Apple Silicon (arm64) laptop, macOS, PostgreSQL
16.2 embedded via `pgserver`, API and DB on the same host.

---

## Setup (once)

```bash
source .venv/bin/activate
pip install -r requirements-dev.txt
brew install k6                                   # load generator (free)
python bench/local_pg.py python bench/seed.py --events 1000000   # 1M synthetic events
# API on that Postgres, in another terminal:
python bench/local_pg.py python scripts/run_server.py
```

Everything is offline: `GEMINI_API_KEY` stays empty, TTS uses the offline
engine, and embeddings use the lexical backend unless you choose otherwise.

---

## B1: Event history, OFFSET vs keyset pagination ✅ measured

**Database level** (`python bench/local_pg.py python bench/explain.py`).
1,000,000 events, hot lesson with 100,199 events, page size 50. Each value is
the median of 5 warm `EXPLAIN ANALYZE` runs. Full table: [bench/B1_explain.md](bench/B1_explain.md).

| Page | OFFSET, no composite index | OFFSET + index | **Keyset + index** |
|---:|---:|---:|---:|
| 1 | 175.2 ms | 0.012 ms | 0.013 ms |
| 200 | 199.8 ms | 0.656 ms | 0.010 ms |
| 1999 | 21.3 ms | 21.5 ms | **0.039 ms** |

Keyset is flat at any depth; OFFSET grows linearly with depth (**~550×** slower
at page 1999). Cost: a 74 MB index.

**HTTP level** (`bench/http_smoke.py`, 16 concurrent, closed loop, local PG):

| Depth | Mode | p50 | p95 | req/s |
|---:|---|---:|---:|---:|
| 50 | offset | n/a | 37.3 ms | n/a |
| 50 | keyset | n/a | 36.9 ms | n/a |
| 1500 | offset | 42.4 ms | 95.7 ms | 314 |
| 1500 | **keyset** | **21.0 ms** | **37.0 ms** | **726** |

At shallow pages the HTTP/JSON overhead dominates, so the two are equal. At
depth 1500, keyset gives **2.6× lower p95 and 2.3× the throughput**.

**k6 (resume-grade), to run:**
```bash
bench/run_bench.sh B1 offset bench/k6/b1_events_pagination.js -e MODE=offset -e DEPTH=1500 -e RATE=200
bench/run_bench.sh B1 keyset bench/k6/b1_events_pagination.js -e MODE=keyset -e DEPTH=1500 -e RATE=200
```

## B2: Lesson list, N+1 vs batched loading ✅ measured (smoke)

`LESSON_LIST_STRATEGY=naive` (one query per lesson for nodes, report and
escalation) vs `batched` (constant number of `IN (…)` queries). Restart the
API between variants. `bench/http_smoke.py b2`, 16 concurrent, local PG.

| Strategy | p50 | p95 | req/s | SQL queries per request |
|---|---:|---:|---:|---|
| naive | 369 ms | 401 ms | 44 | grows with lesson count |
| **batched** | **92 ms** | **116 ms** | **174** | constant (asserted in `test_pagination_and_queries.py`) |

That is **3.5× lower p95 and 4× the throughput**.

k6, to run: `bench/run_bench.sh B2 naive bench/k6/b2_lessons_list.js -e STRATEGY=naive -e RATE=100`
(then restart with `batched`).

## B3: RAG retrieval cache ✅ measured

`python bench/rag_cache_bench.py --queries 400 --repeat 0.4` (lexical
backend, in-process cache). Raw output: `bench/results/B3_rag_cache.json`.

| | No cache | Shared cache |
|---|---:|---:|
| Repeated-query p95 | 1.297 ms | **0.025 ms** |
| Mean (all queries) | 1.264 ms | 0.739 ms |
| Retrievals executed | 400 | 228 |
| Hit rate | n/a | 0.43 |

The honest reading: **43% of retrieval work saved** at a 40% repeat rate, and
repeated questions are about 50× faster. Overall p95 does **not** improve,
because the tail is made of misses. With real embeddings and the reranker
(`EMBEDDING_BACKEND=e5`, free model download) the absolute savings per hit
are much larger. Re-run it that way for a stronger number.

## B4: Time until "render accepted", sync vs queued, to run

* Before: `python bench/render_sync_bench.py --runs 5` (full offline pipeline,
  synchronous. The learner waits this long).
* After: API with `RENDER_WORKER_INPROCESS=false`, then
  `bench/run_bench.sh B4 queued bench/k6/b4_render_request.js -e RATE=20`.
  This gives the p95 of the `202 Accepted`.
* Report it as: "render request p95: X s (synchronous) → Y ms (202 + job id)".

## B5: Duplicate work under client retries, to run

API with `CHAOS_DROP_RESPONSE_RATE=0.05` (drops 5% of responses *after*
commit; refused in production).
```bash
k6 run -e MODE=naive      bench/k6/b5_retries.js   # new key per retry
k6 run -e MODE=idempotent bench/k6/b5_retries.js   # same key per retry
python bench/count_jobs.py --since <start ISO> --logical <logical_requests from k6>
```
Expected: naive creates duplicates of about the drop rate; idempotent creates **0**.

## B6: WebSocket soak with forced reconnects, to run

```bash
python bench/ws_publisher.py --lessons 20 --rate 1 --duration 1900
k6 run -e SOCKETS=200 -e LESSONS=20 -e DURATION=30m -e RECONNECT_SEC=45 bench/k6/b6_ws_soak.js
```
Target: `missed_events = 0`, `duplicate_events` handled client-side. The
2-replica variant runs through `docker-compose.prod.yml` (nginx → api1/api2,
Redis Streams).

---

After k6 runs: `python bench/summarize.py` writes `bench/results/SUMMARY.md`
(medians across the 3 runs).

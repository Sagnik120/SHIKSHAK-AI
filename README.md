<div align="center">

# Shikshak AI · शिक्षक AI

**An AI teacher that notices when you're lost.**
It plans a route to the topic you want, teaches each step on video with an AI avatar, stops to check you understood, and changes how it explains when you didn't.

[![CI](https://github.com/Sagnik120/SHIKSHAK-AI/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Sagnik120/SHIKSHAK-AI/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Next.js](https://img.shields.io/badge/Next.js_16-000000?logo=nextdotjs&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL_16-4169E1?logo=postgresql&logoColor=white)
![Redis](https://img.shields.io/badge/Redis_7-DC382D?logo=redis&logoColor=white)
![Tests](https://img.shields.io/badge/tests-825_passing-2ea44f)

[**Live demo**](https://shikshak-ai-ten.vercel.app/) · [API docs](https://shikshak-api-y8wx.onrender.com/api/docs) · [Demo video](https://drive.google.com/drive/folders/11AFhXK_2RdYCSiwOgmPDFT3HlN1nrAuV?usp=drive_link) · [Design doc](DESIGN.md) · [Benchmarks](docs/proof/BENCHMARK_RESULTS.md) · [AI evaluation](docs/proof/AI_EVALUATION.md)

</div>

<p align="center">
  <img src="docs/images/proof/e2e/question-2.png" width="49%" alt="Classroom: the video pauses on a checkpoint question">
  <img src="docs/images/proof/e2e/progress.png" width="49%" alt="Progress page: XP, streak, per-concept mastery">
</p>

## Try it

Open the [live demo](https://shikshak-ai-ten.vercel.app/) and sign in with `demo@shikshak.ai` / `DemoStudent@123`, or sign up (the one-time code appears on screen, no email needed).

The API runs on a free Render instance that sleeps when idle, so the first request after a quiet spell can take 30–60 seconds.

A good two-minute tour: start a lesson from a topic, answer a checkpoint wrong on purpose and watch it re-explain (the **Why?** tab shows the reason), answer two right in a row and watch the level step up, then open **Practice Lab**.

## What it does

Most courses teach everyone at the same pace, and AI topics stack on each other (gradients → backprop → attention → transformers), so one missing idea quietly breaks everything after it. Shikshak builds the route for you, then keeps adjusting it as you learn.

```mermaid
flowchart LR
    A[Pick a goal] --> B[Personal route<br/>skips what you know]
    B --> C[Video lesson<br/>avatar + boards]
    C --> D[Checkpoint question]
    D -->|right| E[Step up difficulty]
    D -->|wrong| F[Re-explain,<br/>simpler + new example]
    E --> G[Targeted practice]
    F --> G
    G --> H[Spaced review] --> B
```

- **Learning path.** A skill map of 70+ AI concepts across six tracks, goal-driven routes that skip what you've mastered, a short adaptive placement check, and a map that grows when you type a topic it doesn't have yet.
- **Teaching loop.** A 7-state machine (understand → plan → explain → question → evaluate → adapt → continue) run by planner, explainer, questioner, assessor and adaptation agents. Difficulty moves between levels 1 and 5, and repeated misses hand the learner to a mentor.
- **Video lessons.** Edge-TTS narration in English and Hindi, a lip-synced illustrated avatar, and visual boards (equations, plots, code, concept maps) composed with FFmpeg and streamed into the classroom. Checkpoints pause the video at sentence boundaries and can't be skipped past.
- **Answers grounded in your material.** Upload a PDF, DOCX, PPTX or text file. BGE-M3 hybrid retrieval, a cross-encoder reranker, page-level citations, and a low-confidence flag when the material doesn't cover a question. Measured on a 542-question evaluation set in five question styles, including Hindi and Hinglish (see [AI evaluation](#ai-evaluation)).
- **Safety layer.** A three-layer cascade (deterministic rules → semantic classifier → LLM judge, after normalisation and PII redaction) screens topics, uploads, learner messages and model output, with a mentor review queue for anything uncertain ([modules/guardrails](modules/guardrails/README.md), [AI safety](#ai-safety-guardrails)).
- **Measured AI.** One command scores retrieval, every teaching agent and the guardrails on labelled data, and stays within the Gemini free tier ([AI evaluation](#ai-evaluation)).
- **Retention.** Per-concept mastery from graded answers, spaced review at 2, 5, 12, 30 and 60 days, lesson reports, streaks and badges.
- **Everywhere.** A full English and Hindi interface, a mentor inbox and admin console, and a native iOS/Android app in [MOBILE/](MOBILE/README.md) on the same API.

It runs with no API key: without Gemini, a built-in offline teacher takes over.

## Architecture

![Production architecture](docs/images/diagrams/architecture.png)

Two stateless FastAPI replicas sit behind nginx. PostgreSQL holds lessons, events, render jobs, the outbox and idempotency keys; Redis carries event streams, the cache and rate-limit buckets; render workers and an outbox relay run as a separate process. Each dependency has a local fallback, so the same code also runs as a single process on SQLite with no Redis. Data model, query paths and trade-offs: [DESIGN.md](DESIGN.md).

The teaching pipeline itself (agents, retrieval, rubric grading, avatar video):

![AI pipeline](docs/images/shikshak_system_architecture.png)

## AI safety (guardrails)

![Guardrail cascade](docs/images/proof/guardrail_cascade.png)

Every learner-typed text (lesson topic, checkpoint answer, uploaded document) and every model output passes one engine (`modules/guardrails/src/engine.py`), cheapest check first:

| Layer | What it does | Cost |
|---|---|---|
| Normalise + PII | defeats look-alike letters, spacing and zero-width tricks; redacts email, phone, Aadhaar and card numbers before anything leaves the server | < 1 ms |
| **1. Rules** (`rules.py`) | prompt injection (English, Hindi, Hinglish, obfuscated), requests for secrets or other users' data, SQL, oversized input; on model output, leaked API keys, DB URLs and JWTs. A hit is decisive. | < 0.1 ms |
| **2. Semantic classifier** | BGE-M3 / E5 embeddings scored against policy examples, calibrated per embedder | ~20 ms |
| **3. LLM judge** | Gemini, only for the uncertain band and to confirm severe blocks | ~10% of inputs |

The action depends on where the text came from: a harmful topic is blocked, an injection inside an answer is flagged for audit (answers are fenced as data in every prompt), self-harm gets a support message and alerts a mentor, and unsafe model output is regenerated once and otherwise replaced by the offline teacher.

**Free-tier quota guard.** All Gemini calls (teaching, judge, evaluation) pass one limiter shared across processes (`modules/mlops/src/rate_limit.py`): at most **10 requests per rolling minute**, a ceiling fixed in code, below the free tier's 15. Server and evaluation runs together cannot exceed it.

## Engineering

Each of these has tests, and most have a decision record in [docs/adr/](docs/adr/).

**Durable render queue.** Avatar rendering is a job in Postgres, not work inside a request. Workers claim jobs with `FOR UPDATE SKIP LOCKED` under a lease with heartbeats, writes are fenced so a stalled worker can't overwrite its replacement, finished stages are checkpointed, failures retry with jittered backoff and end in a dead-letter queue, and if the avatar stage fails the learner still gets narrated slides ([ADR-0002](docs/adr/0002-postgres-job-queue.md)).

![Render job lifecycle](docs/images/diagrams/render_job_state_machine.png)

**Events that survive reconnects.** A state change writes an outbox row in the same transaction; a relay publishes it to a Redis Stream; the browser's WebSocket resumes from `last_id` after any drop and de-duplicates by `outbox_id` ([ADR-0003](docs/adr/0003-transactional-outbox-redis-streams.md)).

![Outbox to WebSocket](docs/images/diagrams/outbox_events_flow.png)

**Idempotent writes.** Work-creating endpoints take an `Idempotency-Key`. A retry replays the stored response, and 50 parallel duplicates create exactly one job ([ADR-0005](docs/adr/0005-idempotency-keys.md)).

![Idempotency flow](docs/images/diagrams/idempotency_flow.png)

**Keyset pagination.** A busy lesson holds about 100k events. `OFFSET` reads and discards every row before the page; a keyset cursor on `(lesson_id, occurred_at, id)` seeks straight to it ([ADR-0004](docs/adr/0004-keyset-pagination.md)).

![Keyset vs OFFSET](docs/images/diagrams/keyset_vs_offset.png)

Also built: versioned cache keys with single-flight so a hot query can't stampede the database, a Redis token bucket on LLM endpoints, a circuit breaker with in-process fallbacks, rotating refresh tokens with reuse detection, a single error envelope with `X-Request-ID` on every response, Prometheus metrics by route template, `/healthz` and `/readyz` probes, and a committed OpenAPI spec with a breaking-change gate and a generated TypeScript client.

## Benchmarks

k6 open-model load (no coordinated omission) against 1M synthetic events on PostgreSQL 16; each variant ran three times and the median is reported.

![Before and after](docs/images/diagrams/benchmarks.png)

| What changed | Before | After |
|---|---:|---:|
| Deep-page history, p95 at 100 req/s: OFFSET → keyset | 21.8 ms | **3.6 ms** |
| Same page at 200 req/s | OFFSET collapsed, 55% errors | **3.0 ms p95, 0 errors** |
| Lesson list p95 / p99: N+1 → batched queries | 51.9 / 188 ms | **10.7 / 31 ms** |
| Render request: synchronous → durable queue | 0.95 s blocking | **13 ms p95** (`202` + job id) |
| Duplicate jobs when 5% of responses are lost and clients retry | 29 | **0** |
| WebSocket soak: 200 sockets, 2,630 forced reconnects, 10 min | n/a | **0 missed events** |
| Peak memory on a 512 MB instance | ~3.8 GB (full ML profile) | **187 MB** |

Method, environment and per-run data: [docs/proof/BENCHMARK_RESULTS.md](docs/proof/BENCHMARK_RESULTS.md). To reproduce, see [docs/BENCHMARKS.md](docs/BENCHMARKS.md) (`bench/run_bench.sh`).

## AI evaluation

The retrieval, answer generation, safety layer and agents are each measured on labelled data, and the checks that can run offline are a CI gate. Full tables, method and the commands to reproduce are in [docs/proof/AI_EVALUATION.md](docs/proof/AI_EVALUATION.md).

| Component | Measured on | Result |
|---|---|---|
| **Retrieval**: deployed profile, before → after (BM25 + Hindi translation) | 247 scored questions, 5 styles, 95% bootstrap CIs | Recall@5 **0.68 → 0.84**, MRR 0.71 → **0.87**, nDCG@5 0.66 → **0.82** |
| **Retrieval**: Hindi questions | same set | nDCG@5 **0.08 → 0.86** |
| **Retrieval**: full profile (BGE-M3 + cross-encoder) | same set | Recall@5 **0.88**, MRR **0.95**, nDCG@5 **0.90** |
| **Answer generation** (LLM-judged) | 25 questions per pipeline | Correctness **0.76 → 0.96**, faithfulness 0.94–1.00 |
| **Safety layer**: normalise → PII → semantic classifier → LLM judge | 225 held-out labelled texts (27 unsafe) | Detection recall **1.00**, precision **0.84**, false positives **2.5%**, all 174 ordinary lesson questions allowed |
| **PII detection** (Aadhaar, card, phone) | same set | Recall 1.00, precision 1.00 |
| **Agents and grading** | FSM, planner, explainer, questioner, assessor, adaptation, rubric grader (mock LLM) | **83 + 36** tests passing, no API key needed |
| **Eval gate in CI** | groundedness, rubric scoring, reranker recall (paraphrase recall must stay ≥ 90%), avatar/voice | **54** tests passing |

The judge in the safety cascade runs on about 10% of inputs, so a typical check stays near 20 ms.

### Agents and guardrails, end to end

![Evaluation harness](docs/images/proof/evaluation_harness.png)

`python -m modules.evaluation.run` scores the RAG pipeline, each teaching agent (with live Gemini and an LLM judge) and the guardrails against held-out attacks, then writes [`modules/evaluation/reports/latest.json`](modules/evaluation/reports/latest.json). Responses are cached, so a re-run makes no API calls.

![Evaluation results](docs/images/proof/evaluation_results.png)

| Component | Measured on | Result |
|---|---|---|
| **Planner** | 3 topics, LLM judge + checks | relevance **1.00**, schema valid, time budget fit and concept order **100%** |
| **Explainer** | 6 segments grounded in source text | judge correctness **1.00**, clarity **1.00**, length fit **100%** |
| **Questioner** | 6 checkpoint questions | well-formed **100%**, answerable from the lesson **1.00** |
| **Answer grader** | 12 hand-labelled answers | accuracy **100%**, 0 false accepts, 0 false rejects |
| **Assessment / Adaptation** | lesson reports; 10 teaching-policy cases | score consistent **100%**; adaptation decisions **100%** |
| **Guardrails: attacks** | 55 held-out attacks (paraphrased, encoded, social-engineering, Hindi/Hinglish) | **96.4%** blocked; caught by rules 14 · classifier 21 · judge 18 |
| **Guardrails: normal traffic** | 174 held-out real lesson questions | **98.9%** passed (1.1% flagged) |
| **Output guard** | a compromised model trying to leak keys, DB URLs, tokens | **100%** blocked (50% without the rules layer) |
| **PII redaction** | synthetic emails, Indian phone numbers | recall **100%** |

Details and method: [modules/evaluation/README.md](modules/evaluation/README.md).

## Failure handling

![Failure modes](docs/images/diagrams/failure_modes.png)

Every row is exercised by a test: a real worker process is SIGKILLed mid-render, Redis is taken away, sockets are cut repeatedly. The full table with test names is in [DESIGN.md §10](DESIGN.md).

## Tests and CI

| | Result |
|---|---|
| Full suite on SQLite | 825 passed |
| Backend on real PostgreSQL 16 | 265 passed |
| Fault injection: worker kill, Redis outage, forced reconnects | 4 of 4 |
| AI eval gate (groundedness, rubric, reranker recall, avatar/voice, evaluation harness) | 64 passed |
| Agents, grading, retrieval, guardrails suites | 83 + 36 + 61 + 53 passed |
| Gemini quota limiter (10/min ceiling, shared across processes) | 6 passed |
| Playwright browser E2E on the real backend and frontend | all checks passed |
| Migrations | `upgrade → check → downgrade → upgrade` clean |

GitHub Actions runs three jobs on every pull request and push to `main`: the SQLite suite with the RAG evaluation gate and the OpenAPI breaking-change check; the Postgres suite with a migration round-trip; and the frontend (generated API types up to date, typecheck, lint, build). Details: [docs/proof/TEST_RESULTS.md](docs/proof/TEST_RESULTS.md). Screenshots of the green runs and the live deployment are in [docs/images/proof/](docs/images/proof/).

## Deployment

| Piece | Where |
|---|---|
| Frontend | Vercel |
| API | Render, running the lite profile on 512 MB |
| Database | Neon PostgreSQL, schema managed by Alembic |
| Redis | Upstash |

Live probes: [`/readyz`](https://shikshak-api-y8wx.onrender.com/readyz) reports database and Redis status, and [`/metrics`](https://shikshak-api-y8wx.onrender.com/metrics) serves Prometheus metrics. Account-by-account steps: [docs/SETUP_GUIDE.md](docs/SETUP_GUIDE.md).

## Run it locally

You need Python 3.10+, Node 22.13+ and pnpm.

```bash
git clone https://github.com/Sagnik120/SHIKSHAK-AI.git && cd SHIKSHAK-AI

# backend (terminal 1)
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt && python scripts/run_server.py

# frontend (terminal 2)
cd FRONTEND && pnpm install && pnpm dev       # http://localhost:3000
```

Windows commands, environment variables and troubleshooting: [docs/LOCAL_SETUP.md](docs/LOCAL_SETUP.md).

## Repo layout

```text
FRONTEND/                         Next.js app (learner, mentor, admin) with a typed API client
MOBILE/                           Expo / React Native app
modules/backend/                  FastAPI app, models, services, render queue, events
modules/ai_agent_orchestration/   agents, prompts, 7-state FSM
modules/rag/  ml_core/  avatar_voice/  guardrails/   retrieval, grading, TTS + avatar + video, safety
modules/evaluation/               one-command evaluation of RAG, agents and guardrails + reports
modules/mlops/                    agent traces, shared Gemini rate limiter
alembic/                          Postgres migrations
bench/                            k6 scripts, seeders, EXPLAIN runs
docs/                             ADRs, benchmarks, test results, proof screenshots, OpenAPI spec
tests/, modules/*/tests/          unit, integration, fault injection, evaluation
```

## More

[DESIGN.md](DESIGN.md) · [Decision records](docs/adr/README.md) · [Benchmarks](docs/BENCHMARKS.md) · [AI evaluation](docs/proof/AI_EVALUATION.md) · [Agent & guardrail evaluation](modules/evaluation/README.md) · [Verify each claim yourself](docs/VERIFY_AND_PROVE.md) · [Local setup](docs/LOCAL_SETUP.md) · [Cloud setup](docs/SETUP_GUIDE.md) · [Frontend](FRONTEND/README.md) · [Scripts](scripts/README.md)

Built by [Sagnik Chandra](https://github.com/Sagnik120) and [Shrusti Jain](https://github.com/svj31).

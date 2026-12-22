# Setup guide: finish the project, step by step

The fastest path from "the code is done" to "deployed, measured and
provable", using only free tiers. Each step says **where** you do it (🌐
website, 💻 terminal), **how long** it takes, and **how you know it worked**.

> **Secrets rule:** keys and URLs go only into `.env` (git-ignored) or the
> host's secret settings. Never into code, docs, commits or chat.

---

## Time plan

| Phase | What | Required? | Hands-on | Waiting |
|---|---|---|---|---|
| 1 | Local check: tests, frontend build | ✅ | 15 min | 10 min |
| 2 | Benchmarks with k6 (the resume numbers) | ✅ | 45 min | 30 min |
| 3 | Browser E2E test (Playwright, on your Mac) | ✅ | 10 min | 10 min |
| 4 | Neon Postgres | ✅ | 10 min | – |
| 5 | Upstash Redis | ✅ | 5 min | – |
| 6 | GitHub + CI | ✅ | 15 min | 15 min |
| 7 | Deploy API on **Render** (cloud profile) | ✅ | 20 min | 10 min |
| 8 | Deploy frontend on Vercel + live check | ✅ | 15 min | 3 min |
| 9 | **Grafana Cloud** live production dashboard | ✅ | 20 min | 10 min |
| 10 | Docker multi-replica stack (local) | ⭐ optional, high value | 20 min | 20–30 min build |
| 11 | Gemini key | optional | 5 min | – |
| 12 | Diagrams + README polish | ✅ | 40 min | – |

**Total: about 3.5 h of hands-on work, about 5 h end to end** (one long sitting or two short ones).
If you're short on time, skip phase 10. Everything else gives a complete,
deployed, measured project.

**Order:** 1 → 2 → 3 → 4 → 5 → 6 → 7 → 8 → 9 → 12, and 10 if you have time.

---

## The deployment story: how to present it

This is how you **describe** the free-tier constraint. It's a strength,
not a compromise.

The app has **two deployment profiles from one codebase, chosen by
configuration only**:

| | **Full profile** (local / Docker / any ≥4 GB host) | **Cloud profile** (Render free, 512 MB) |
|---|---|---|
| Retrieval | Hybrid: BGE-M3 dense + sparse, RRF fusion, cross-encoder reranker | Hybrid lexical retrieval (hashed embeddings + BM25-style signal + lexical rerank) |
| Video | 1080p talking-head avatar + slides + voice | Narrated slides + voice (low-res, 1 thread) |
| Dependencies | `requirements.txt` (torch, transformers) | `requirements-lite.txt` (no torch) |
| Memory | ~3.8 GB peak (model loading) | **187 MB peak, measured** during a real lesson with video render on Postgres |
| Data plane | Postgres, Redis, queue, outbox, metrics | **identical** |

**How to say it (resume, README, interviews):**
> "Designed config-driven deployment profiles: the full ML profile (BGE-M3
> hybrid retrieval, cross-encoder reranking, talking-head video) runs locally
> and in Docker, while the same codebase runs on a 512 MB free instance with a
> dependency-free retrieval backend and a slides-only renderer. That took peak memory from about 3.8 GB to
> 187 MB, with the full Postgres/Redis data plane unchanged."

**Rules for showcasing:**
* Demo videos and screenshots of **AI quality** (avatar video, RAG answers):
  record them from the **full profile on your Mac**. Label them "local full profile".
* Screenshots of **production engineering** (live URL, `/readyz` with Neon and
  Upstash, Grafana Cloud, CI): take them from the **cloud deployment**.
* The live link is for "it really runs in production". The local recording is for "this
  is what the AI does". Both are true. Just never claim the live site runs the
  avatar model.
* The avatar talking head is the one thing the cloud profile drops. Prefer
  "the cloud profile renders narrated slides" over "degraded".

---

## Answers to the common questions

**Grafana: local or cloud?** **Cloud** is the one to showcase: a *live dashboard of
the deployed production API* (real traffic, real Neon/Upstash latency) that you
can open in an interview. Grafana Cloud's free tier costs nothing. The local Docker
Grafana (phase 10) is a bonus that shows the **multi-replica topology** (nginx →
2 APIs + a worker). Do it if you have time.

**Is the production Docker stack required?** No. It's an optional local demo of
2 replicas, nginx, a separate worker, and the Redis-outage behaviour. It needs
about 2 GB of RAM idle and 3.5–4.5 GB under use (give Docker Desktop 6 GB on your 16 GB Mac),
about 6 GB of disk, and a 15–30 min first build.

**Is the browser E2E test done on the web?** No. Playwright runs **on your Mac**
against local servers. On the live site you do a 5-minute manual
click-through (phase 8).

**Should benchmarks be re-run on Neon/Upstash?** No. The local numbers are
valid as long as you state the setup (1M rows, PostgreSQL 16, local, k6, median of 3
runs). Benchmarking over the internet against free tiers measures your Wi-Fi
and the free-tier throttling, not your code, and can exhaust quotas. Re-run the
HTTP numbers with **k6** (phase 2) and use those. The cloud gives you
**production proof** instead: the live URL, green `/readyz`, the Grafana Cloud
dashboard, and green CI.

---

## Phase 1: Local check (💻, ~25 min)

```bash
cd "/Users/shrustijain/Documents/Off Campus Placement/SHIKSHAK-AI"
source .venv/bin/activate
pip install -r requirements-dev.txt
cp -n .env.example .env          # won't overwrite an existing .env
```
Keep `GEMINI_API_KEY=` **empty** in `.env` for now.
```bash
pytest -q                              # ✅ ~789 passed, 1 skipped (~4 min)
python scripts/run_tests_postgres.py   # ✅ ~265 passed on real PostgreSQL 16
cd FRONTEND && pnpm install && pnpm typecheck && pnpm build && cd ..
```
📸 Screenshot both pytest summary lines.

---

## Phase 2: Benchmarks with k6 (💻, ~1 h 15 min)

Close heavy apps and keep the laptop on its charger.

**2.1 One-time setup**
```bash
brew install k6
python bench/local_pg.py python bench/seed.py --events 1000000   # ~1–2 min
```

**2.2 B1: offset vs keyset.** Terminal A:
```bash
python bench/local_pg.py python scripts/run_server.py
```
Terminal B:
```bash
bench/run_bench.sh B1 offset bench/k6/b1_events_pagination.js -e MODE=offset -e DEPTH=1500 -e RATE=200
bench/run_bench.sh B1 keyset bench/k6/b1_events_pagination.js -e MODE=keyset -e DEPTH=1500 -e RATE=200
```

**2.3 B2: N+1 vs batched.** Restart A with
`LESSON_LIST_STRATEGY=naive python bench/local_pg.py python scripts/run_server.py`, then in B:
`bench/run_bench.sh B2 naive bench/k6/b2_lessons_list.js -e STRATEGY=naive -e RATE=100`.
Restart A with `LESSON_LIST_STRATEGY=batched`, then in B:
`bench/run_bench.sh B2 batched bench/k6/b2_lessons_list.js -e STRATEGY=batched -e RATE=100`.
If k6 shows many failures or dropped iterations, lower `RATE` (for example 50) **for both variants**.

**2.4 B4: render request, sync vs queued**
```bash
python bench/render_sync_bench.py --runs 5          # "before": prints the median full render time
```
Restart A with `RENDER_WORKER_INPROCESS=false`, then
`bench/run_bench.sh B4 queued bench/k6/b4_render_request.js -e RATE=20`.

**2.5 B5: duplicates under retries.** Restart A with `CHAOS_DROP_RESPONSE_RATE=0.05`.
Note the time with `date -u +%FT%TZ`, then:
```bash
k6 run -e MODE=naive bench/k6/b5_retries.js
python bench/count_jobs.py --since <time> --logical <logical_requests from k6 output>
```
Repeat with `-e MODE=idempotent` and a new start time. Expect duplicates > 0 for naive and **0** for idempotent.
Restart A without the chaos variable afterwards.

**2.6 B6: WebSocket soak (10-min version).** Restart A with `ACCESS_TOKEN_TTL_MIN=60`.
```bash
python bench/local_pg.py python bench/ws_publisher.py --lessons 20 --rate 1 --duration 700   # terminal C
k6 run -e SOCKETS=200 -e LESSONS=20 -e DURATION=10m -e RECONNECT_SEC=45 bench/k6/b6_ws_soak.js
```
Target: `missed_events = 0`.

**2.7 Summarise:** `python bench/summarize.py` writes `bench/results/SUMMARY.md`.
Copy the medians into `docs/BENCHMARKS.md` ("to run" rows), the README table and your resume.

---

## Phase 3: Browser E2E (💻, ~20 min)

```bash
pip install playwright
playwright install chromium
python scripts/e2e_next_frontend.py
```
It starts the backend and frontend itself, signs up, runs a lesson with checkpoints,
does review and practice, and opens the admin portal. ✅ All checks pass. 📸 the final output.

**While the full profile is running locally, record your AI demo now:**
`python scripts/run_server.py` plus `cd FRONTEND && pnpm dev`, log in as
`demo@shikshak.ai` / `DemoStudent@123`, and screen-record (Cmd+Shift+5) a lesson
with the avatar video and a checkpoint question. That recording is your
"AI quality" showcase.

---

## Phase 4: 🌐 Neon Postgres (~10 min)

1. https://neon.tech → **Sign up** with GitHub.
2. **Create project**: name `shikshak`, Postgres **16**, region **AWS US East (Ohio)**
   or **Singapore**. Pick the region where you'll create the Render service
   (Render offers Oregon, Ohio, Virginia, Frankfurt and Singapore). Same region means faster API responses.
3. Dashboard → **Connect** → turn on **Connection pooling** → copy the string.
4. 💻 Create the schema from your Mac:
   ```bash
   export NEON_URL='postgresql+psycopg://<everything after postgresql:// from Neon>'
   DATABASE_URL="$NEON_URL" alembic upgrade head
   DATABASE_URL="$NEON_URL" alembic check     # ✅ "No new upgrade operations detected."
   ```
5. 🌐 Neon → **Tables** shows `users`, `lessons`, `render_jobs`, `outbox_events`, … 📸

Never run `bench/seed.py` against Neon.

## Phase 5: 🌐 Upstash Redis (~5 min)

1. https://upstash.com → sign up with GitHub → **Create Database** → Redis,
   name `shikshak`, the **same region** as Neon/Render, TLS on, Free.
2. **Connect** → copy the `rediss://default:…@….upstash.io:6379` URL.
3. 💻 Check:
   ```bash
   REDIS_URL='rediss://…' python -c "from modules.backend.src.core.redis_client import ping; print(ping())"   # True
   ```

## Phase 6: 🌐 GitHub + CI (~30 min)

1. Push the repo to GitHub (you run git). Check that `.env` is **not** staged first.
2. **Actions** tab → the `ci` workflow runs (no secrets needed; it starts its own
   Postgres and Redis). ~15 min.
3. ✅ Three green jobs: `backend-sqlite`, `backend-postgres`, `frontend`. 📸 and save the link.
4. If `frontend` fails on "Generated API types are up to date": run
   `cd FRONTEND && pnpm gen:api`, commit, and push.
5. **Settings → Branches → Add rule** for `main` → *Require status checks* → select all three.
6. README badge: `![CI](https://github.com/<you>/<repo>/actions/workflows/ci.yml/badge.svg)`.

## Phase 7: 🌐 Deploy the API on Render, cloud profile (~30 min)

Use Render's **native Python runtime**, **not Docker**. The Dockerfile builds
the full ML image, which doesn't fit 512 MB. The cloud profile installs no torch.

1. https://render.com → sign up with GitHub → **New → Web Service** → pick the repo.
2. Settings:
   * **Region:** the same as Neon and Upstash
   * **Runtime:** Python 3
   * **Build Command:**
     ```
     pip install -r requirements-lite.txt alembic "psycopg[binary]" redis prometheus-client && alembic upgrade head
     ```
     (The four extra packages are the production data plane; `alembic upgrade
     head` applies migrations on every deploy, so the schema always matches the code.)
   * **Start Command:** `python scripts/run_server.py`
   * **Instance type:** Free
3. **Environment** → add:

   | Key | Value |
   |---|---|
   | `PYTHON_VERSION` | `3.12.8` |
   | `ENVIRONMENT` | `production` |
   | `DATABASE_URL` | your Neon URL in `postgresql+psycopg://…` form |
   | `REDIS_URL` | your Upstash `rediss://…` URL |
   | `SECRET_KEY` | output of `python -c "import secrets;print(secrets.token_urlsafe(48))"` |
   | `DB_AUTO_CREATE` | `false` |
   | `EMBEDDING_BACKEND` | `lexical` |
   | `RERANKER_ENABLED` | `false` |
   | `VIDEO_MODE` | `lite` |
   | `RENDER_WORKERS` | `1` |
   | `EVENT_STREAM_MAXLEN` | `1000` |
   | `REFRESH_COOKIE_SAMESITE` | `none` |
   | `CORS_ORIGINS` | `https://<your-app>.vercel.app` (fill in after phase 8) |

4. **Advanced → Health Check Path:** `/readyz`. Then **Create Web Service**. The build takes ~5–10 min.
5. ✅ Check:
   ```bash
   curl https://<service>.onrender.com/readyz
   # {"status":"ready","checks":{"database":"ok","redis":"ok"}}   📸
   ```
   Render → **Metrics** tab shows memory well under 512 MB. 📸 (good proof of the profile).

**Free-tier behaviour to know (and mention if asked):**
* The service sleeps after ~15 min without traffic, and the first request then takes
  ~30–60 s. Grafana Cloud's scraping (phase 9) keeps it awake, and one service
  running 24/7 fits Render's free monthly instance hours.
* The disk is ephemeral. Accounts, lessons and progress live in Neon, so they're
  safe. Rendered video files are regenerated on demand after a restart.
* Login: the demo accounts are seeded automatically (`demo@shikshak.ai` /
  `DemoStudent@123`), and the signup OTP is shown on screen, so no email setup is needed.

## Phase 8: 🌐 Frontend on Vercel + live check (~20 min)

1. https://vercel.com → sign up with GitHub → **Add New → Project** → import the repo
   → **Root Directory `FRONTEND`**.
2. Env var `NEXT_PUBLIC_BACKEND_URL=https://<service>.onrender.com` → **Deploy**.
3. Copy the Vercel URL into Render's `CORS_ORIGINS` (Render redeploys).
4. **Live check (5 min):** open the Vercel URL → sign up (OTP on screen) →
   start a lesson from a topic → the narrated-slides video plays → answer a
   checkpoint → the dashboard shows progress. 📸 2–3 screenshots. Then Neon →
   Tables → `lessons` shows your new row. That's the full cloud path proven.

## Phase 9: 🌐 Grafana Cloud live dashboard (~30 min)

1. https://grafana.com → **Create free account** → create a stack (a name like
   `shikshak`, the region closest to Render).
2. In your stack: **Connections → Add new connection → search "Metrics Endpoint"**.
   * Scrape job name: `shikshak-api`
   * Scrape URL: `https://<service>.onrender.com/metrics`
   * Interval: **every 1 minute**
   * Auth: if "no auth" isn't offered, pick **Basic** and enter any dummy
     user/password. `/metrics` ignores them.
   * **Test connection** → **Save scrape job**.
3. Find the data source's UID: **Connections → Data sources** → click the
   `grafanacloud-…-prom` source. The UID is the last part of the browser URL.
4. Import the dashboard: open `deploy/grafana/dashboards/shikshak.json` in a
   text editor, **copy everything**, and in the copy (not the file) replace every
   `"uid": "prom"` with `"uid": "<your UID>"`. Then in Grafana: **Dashboards → New →
   Import** → paste → Import.
5. Make some traffic: use the live site for a few minutes, or
   ```bash
   for i in $(seq 1 100); do curl -s -o /dev/null https://<service>.onrender.com/readyz; done
   ```
6. 📸 Screenshot the dashboard (p95 by route, requests by status, render outcomes,
   outbox backlog). **Share → Snapshot → Publish** gives a public read-only
   link you can put on your resume or in the README.

Your `/metrics` exposes only aggregate counters and route templates (no user
data), so a public scrape is acceptable for a demo.

## Phase 10 (optional): Docker multi-replica stack locally (~45 min, mostly build)

Shows nginx → 2 API replicas → Postgres/Redis, a separate worker, Prometheus
and Grafana, plus the Redis-outage demo. It runs the **full profile**.

1. 🌐 https://www.docker.com/products/docker-desktop/ → Mac (Apple Silicon) → install →
   open → accept the personal-use terms → skip sign-in. Settings → Resources →
   **Memory 6 GB** → Apply.
2. 💻 In `.env` set `SECRET_KEY=<random>` and `CORS_ORIGINS=http://localhost:3000`, and
   make sure `CHAOS_DROP_RESPONSE_RATE` is unset or 0.
3. ```bash
   docker compose -f docker-compose.prod.yml up --build -d     # first build 15–30 min
   docker compose -f docker-compose.prod.yml ps                # migrate exited(0), rest running
   curl -s localhost:8080/readyz
   for i in $(seq 1 200); do curl -s -o /dev/null localhost:8080/readyz; done
   ```
4. Prometheus http://localhost:9090 → Status → Targets: api1 and api2 **UP** 📸.
   Grafana http://localhost:3001 (admin/admin) → Dashboards → Shikshak 📸.
5. Redis-outage demo:
   ```bash
   docker compose -f docker-compose.prod.yml stop redis
   curl -s localhost:8080/readyz        # 200, "redis":"unavailable"   📸
   docker compose -f docker-compose.prod.yml start redis
   ```
6. `docker compose -f docker-compose.prod.yml down`, then quit Docker Desktop.

## Phase 11 (optional): Gemini key (~5 min)

1. https://aistudio.google.com → **Get API key** → create it in a new project.
2. **Never enable billing** on that project. Over quota means a 429 error, never a charge.
3. Put it in Render → Environment as `GEMINI_API_KEY`. Also add
   `LLM_RATE_CAPACITY=5` and `LLM_RATE_REFILL_PER_MIN=5`, so the app's own token
   bucket stops at 5 LLM calls per minute per user, well within the free quota.

## Phase 12: Diagrams + README polish (~40 min)

1. Generate images with `docs/DIAGRAM_PROMPTS.md` in Gemini, fix any labels, and save them to `docs/images/`.
2. Build the benchmark chart from **your k6 numbers** (Google Sheets), not an image model.
3. At the top of the README, add: the **live demo link** (Vercel), the **CI badge**,
   the **Grafana snapshot link**, and the **local demo video** (upload it to
   YouTube as unlisted, or Google Drive).
4. Add a short **"Deployment profiles"** section to the README using the table from
   the top of this guide, with "187 MB peak on the 512 MB cloud profile vs about 3.8 GB full".

---

## Final checklist

- [ ] Tests green (SQLite + Postgres), frontend builds 📸
- [ ] k6 medians in `docs/BENCHMARKS.md` + `bench/results/SUMMARY.md`
- [ ] Playwright E2E passes 📸; local full-profile demo video recorded
- [ ] Neon schema via Alembic 📸; Upstash ping True
- [ ] CI green + branch protection + badge
- [ ] Render `/readyz` green with database ok and redis ok 📸; Render memory graph 📸
- [ ] Vercel live lesson works 📸
- [ ] Grafana Cloud dashboard 📸 + public snapshot link
- [ ] (optional) Docker: 2 replicas UP + Redis-outage demo 📸
- [ ] README: live link, badge, Grafana link, demo video, deployment profiles, diagrams
- [ ] Resume bullets use your k6 numbers and the 187 MB cloud-profile figure

Keep all screenshots in `docs/images/proof/` for interviews.

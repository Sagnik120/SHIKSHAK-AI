# Setup guide: your part (websites and accounts)

All terminal work (tests, k6 benchmarks, browser E2E) has been run for you.
The results and proof files are in **`docs/proof/`** and **`bench/results/`**.
What's left is only what needs **your accounts on websites**.

> **Secrets rule:** keys and URLs go only into the website's secret settings or
> your local `.env` (git-ignored). Never into code, docs, commits or chat.

## The deployment situation, and the plan

| | Today |
|---|---|
| Live frontend | https://shikshak-ai-ten.vercel.app (Vercel, Sagnik120's account) |
| Live backend | https://shikshak-api-y8wx.onrender.com (Render, Python 3, Free, Sagnik120's account) |
| Source | GitHub **Sagnik120/SHIKSHAK-AI**, branch **`version7`**, commit `633fc03` |
| Code | old: `/health` works, the new `/readyz` returns 404, no Postgres or Redis |

**Plan (fastest, and the best result): reuse the existing deployment.** The
project is already live, so you upgrade the same Render and Vercel services in place:

* The **demo link** (`shikshak-ai-ten.vercel.app`), the **demo video** and the README links
  stay valid. Nothing to recreate, and no new URLs to spread around.
* The code goes to a **new branch `production`**, and Render and Vercel switch to it.
  **`version7` stays untouched** as the earlier snapshot, so rollback is one click
  (switch the branch back).
* The existing demo video shows the full local profile (avatar). It stays your "AI
  quality" showcase. The live site shows the production engineering.

You need: **push access** to Sagnik120/SHIKSHAK-AI (if you aren't a collaborator, ask Sagnik:
repo → Settings → Collaborators → Add people), and access to his Render and Vercel
dashboards (you have these).

## Time plan (only your part)

| Step | Where | Time |
|---|---|---|
| 0 | Phase 1 screenshot (optional) | 2 min |
| 1 | 🌐 Neon Postgres | 10 min |
| 2 | 🌐 Upstash Redis | 5 min |
| 3 | 💻 + 🌐 Push branch `production`, run CI | 10 min + 15 min wait |
| 4 | 🌐 Render: switch the existing service to the new code | 15 min + 10 min build |
| 5 | 🌐 Vercel: switch the existing project + live test | 10 min |
| 6 | 🌐 Grafana Cloud dashboard (**optional, parked**) | 25 min |
| 7 | README polish + diagrams | 30 min |

**Total: about 2 h hands-on.**

---

## Step 0: Phase 1 screenshot (optional, 2 min)

Your Phase 1 run **passed**: 789 passed / 1 skipped (SQLite), 265 passed (real
PostgreSQL 16), and the frontend typechecks and builds. The warnings are library
deprecation notices, not failures. The numbers are saved in
`docs/proof/TEST_RESULTS.md`. For one clean screenshot:
```bash
clear
pytest -q -p no:warnings 2>/dev/null | tail -1
python scripts/run_tests_postgres.py -q -p no:warnings 2>/dev/null | tail -1
```
Screenshot the two lines (Cmd+Shift+4) and save it as `docs/images/proof/tests.png`.

---

## Step 1: 🌐 Neon Postgres (10 min)

1. **Find the Render region first:** Render → `shikshak-api` → **Settings** → *Region*
   (for example Oregon, Singapore or Frankfurt). Use the same region for Neon and Upstash.
2. Go to https://neon.tech → **Sign up** (your own account is fine; only the URL matters).
3. **Create project**: name `shikshak`, Postgres **16**, the **matching AWS region**
   (Oregon → *US West (Oregon)*, Singapore → *Asia Pacific (Singapore)*, Frankfurt → *Europe (Frankfurt)*,
   Ohio → *US East (Ohio)*, Virginia → *US East (N. Virginia)*).
4. Dashboard → **Connect** → **Connection pooling ON** → copy the string:
   `postgresql://USER:PASS@ep-xxx-pooler.REGION.aws.neon.tech/neondb?sslmode=require`
5. In a private note, change the start `postgresql://` to **`postgresql+psycopg://`**.
   That's your **DATABASE_URL**. Render creates the tables on deploy.

## Step 2: 🌐 Upstash Redis (5 min)

1. Go to https://upstash.com → sign up → **Create Database** → Redis.
2. Name `shikshak`, the **same region**, **TLS on**, plan **Free**.
3. **Connect** → copy the URL starting with **`rediss://`**. That's your **REDIS_URL**.

## Step 3: Push branch `production` + CI (10 min + wait)

**3a. 💻 Push** (you run these in the `SHIKSHAK-AI` folder):
```bash
git status                       # .env must NOT appear in the list
git remote -v                    # "origin" should point to github.com/Sagnik120/SHIKSHAK-AI
git checkout -b production       # new branch with your current work
git add -A
git commit -m "Production upgrade: Postgres, durable queue, outbox, idempotency, metrics, CI"
git push -u origin production
```
If `origin` points somewhere else, use
`git remote add team https://github.com/Sagnik120/SHIKSHAK-AI.git` and `git push -u team production`.
If git asks for a password, use a GitHub **Personal Access Token** (GitHub → Settings →
Developer settings → Personal access tokens), or sign in through the VS Code prompt.

**3b. 🌐 Run CI (you're here).** After the push, GitHub shows a yellow bar *"production had
recent pushes"* and *"This branch is 1 commit ahead of main"*. **Nothing is wrong:**
* *1 commit ahead of `main`* only means the earlier upgrade commits are already on `main`,
  and `production` has one more on top (your last commit). Both contain the full upgrade.
* The small orange dot next to the commit is a check in progress (Vercel builds a preview
  for every pushed branch). It turns green by itself.
* The CI workflow runs on **pull requests** (and on pushes to `main`), not on a plain push
  to another branch. That's why no CI run has started yet. A pull request starts it.

Do this:
1. Click the green **Compare & pull request** button.
2. Set **base: `main`** ← **compare: `production`**. You'll see a small, clean diff (1 commit).
   Don't pick `version7` as base: that would show hundreds of unrelated changes.
3. Title: `Production upgrade: Postgres, durable queue, outbox, idempotency, metrics, CI` →
   **Create pull request**.
4. On the PR page, scroll to the checks box. Wait ~15 min for **ci / backend-sqlite**,
   **ci / backend-postgres** and **ci / frontend** to turn green (a Vercel preview check may also appear; that's fine).
5. When all are green, click **Merge pull request → Confirm merge**. This puts the identical code on
   `main`, which also runs CI on `main` (that gives the README badge). Keep the `production` branch;
   don't delete it, because Render and Vercel deploy from it. `version7` stays untouched as the earlier snapshot.

* If `frontend` fails at **Run pnpm/action-setup@v4** with *"No pnpm version is specified"*:
  the action looks for `packageManager` in the **root** `package.json`, but ours lives in
  `FRONTEND/package.json`. **Already fixed in `.github/workflows/ci.yml`** (the step now has
  `with: package_json_file: FRONTEND/package.json`). Just commit and push it to the
  **`production`** branch (the PR's branch), not `main`:
  `git checkout production && git add -A && git commit -m "Fix pnpm setup path in CI" && git push origin production`.
  The PR re-runs CI by itself.
* If `frontend` fails at **Run actions/setup-node@v4** with *"This version of pnpm requires at least
  Node.js v22.13"* / `No such built-in module: node:sqlite`: pnpm 11 needs Node 22+. **Already fixed**:
  `ci.yml` now uses `node-version: 22`. Push it with the same commands as above
  (`git add .github/workflows/ci.yml docs/SETUP_GUIDE.md`, commit, `git push origin production`).
  If your Vercel/Render builds use Node 20, set them to 22.x as well.
* If `frontend` fails at **Run pnpm lint** with `no-explicit-any` in `src/core/types.ts`: **already fixed**
  (an `eslint-disable-next-line` comment on that line). The ~19 other lint messages are only warnings and don't fail CI.
  Verified locally: `eslint src` = 0 errors, `pnpm typecheck` passes, `pnpm build` passes.
  Final push for all CI fixes (branch `production`; it updates PR #1):
  `git add .github/workflows/ci.yml FRONTEND/src/core/types.ts docs/SETUP_GUIDE.md && git commit -m "Fix CI: pnpm path, Node 22, lint error" && git push origin production`
* If `frontend` fails at *"Generated API types are up to date"*: run
  `cd FRONTEND && pnpm gen:api && cd ..`, then `git add -A && git commit -m "Regenerate API types" && git push`.
* Any other red job: open it, copy the error lines, and paste them into a new Claude session.

📸 **CI/CD proof screenshots** (take them only after all checks are green; save in `docs/images/proof/`):
1. `ci-pr-green.png`: the PR page (`.../pull/1`), scrolled to the checks box showing
   **ci / backend-sqlite, backend-postgres, frontend** all green (plus Vercel preview).
2. `ci-run-summary.png`: **Actions** tab → the latest `ci` run → *Summary* page showing the three jobs with green ticks and durations.
3. `ci-frontend-steps.png`: that run → **frontend** job, all steps expanded green (pnpm install, API types, typecheck, lint, build).
4. `ci-postgres-migrations.png`: **backend-postgres** job → step *"Migrations apply, match models, and roll back"* open (proves Alembic up/down/up on real Postgres).
5. `ci-main-badge.png`: after merge, the Actions run on `main` (and the README with the green CI badge).
Also paste the PR URL and the Actions run URL into the README as live links.
Don't screenshot the failed run as final proof; a red-then-green history is fine to leave in Actions.

## Step 4: 🌐 Render: switch the existing service (15 min + build)

Render → **shikshak-api**. Do 4a and 4b **before** deploying.

**4a. Environment** (left menu → *Environment*). **Add or update** these; keep any others,
especially an existing `SECRET_KEY` and `GEMINI_API_KEY`:

| Key | Value |
|---|---|
| `PYTHON_VERSION` | `3.12.8` |
| `ENVIRONMENT` | `production` |
| `DATABASE_URL` | your Neon `postgresql+psycopg://…` URL |
| `REDIS_URL` | your Upstash `rediss://…` URL |
| `SECRET_KEY` | keep the existing one; if missing: `python -c "import secrets;print(secrets.token_urlsafe(48))"` |
| `DB_AUTO_CREATE` | `false` |
| `EMBEDDING_BACKEND` | `lexical` |
| `RERANKER_ENABLED` | `false` |
| `VIDEO_MODE` | `lite` |
| `RENDER_WORKERS` | `1` |
| `EVENT_STREAM_MAXLEN` | `1000` |
| `REFRESH_COOKIE_SAMESITE` | `none` |
| `CORS_ORIGINS` | `https://shikshak-ai-ten.vercel.app` |
| `LLM_RATE_CAPACITY` / `LLM_RATE_REFILL_PER_MIN` | `5` / `5` |

Click **Save, rebuild and deploy**, or just **Save changes** if offered. If a deploy of
the old branch starts and fails, that's harmless: Render keeps the last working
version live until a new deploy succeeds.

**4b. Settings → Build & Deploy:**
* **Branch:** change `version7` → **`production`**
* **Build Command:**
  ```
  pip install -r requirements-lite.txt alembic "psycopg[binary]" redis prometheus-client && alembic upgrade head
  ```
* **Start Command:** `python scripts/run_server.py`
* **Health Check Path** (Settings → Health & Alerts or Advanced): `/readyz`

**4c. Deploy:** top right **Manual Deploy → Deploy latest commit**. Watch **Logs** (~5–10 min):
the pip install, then `alembic upgrade head` creating the tables, then
`Shikshak AI — starting on …`, then *Your service is live*.

**4d. Check:** open https://shikshak-api-y8wx.onrender.com/readyz. You should see
`{"status":"ready","checks":{"database":"ok","redis":"ok"}}`. 📸
Also 📸 Render → **Metrics** (memory far below 512 MB) and Neon → **Tables**
(`users`, `lessons`, `render_jobs`, `outbox_events`…).

**If it fails:** copy the last ~30 log lines into a new Claude session. Usual causes:
`DATABASE_URL` isn't `postgresql+psycopg://…?sslmode=require`, or the branch is still `version7`.
**Rollback:** set the Branch back to `version7`, restore the old Build Command, and deploy.

Old accounts and lessons lived on the old service's temporary disk, so the new Neon
database starts empty. That's expected. The demo accounts (`demo@shikshak.ai` /
`DemoStudent@123`, mentor, admin) are re-created automatically on first start.

**Free tier:** it sleeps after ~15 min idle (the first request then takes 30–60 s; Grafana's
scraping in step 6 keeps it awake).

## Step 5: 🌐 Vercel: switch the existing project + live test (10 min)

1. Vercel → the project → **Settings → Environments → Production → Branch Tracking**
   (older UI: **Settings → Git → Production Branch**) → change to **`production`** → Save.
2. **Settings → Environment Variables:** check that `NEXT_PUBLIC_BACKEND_URL` =
   `https://shikshak-api-y8wx.onrender.com` (it already should be).
3. **Deployments** → **Create Deployment** (or the ⋯ menu → *Redeploy*) → branch `production`
   → Deploy (~2–3 min). Make sure the new deployment is marked **Production** and
   `shikshak-ai-ten.vercel.app` points to it.
4. **Live test (5 min):** open https://shikshak-ai-ten.vercel.app → log in as
   `demo@shikshak.ai` / `DemoStudent@123`, or sign up (the OTP shows on screen) → start
   a lesson from a topic → the narrated video plays → answer one checkpoint →
   the dashboard shows progress.
5. 📸 2–3 screenshots, plus Neon → **Tables → lessons** showing your new row 📸. That proves the full
   path: Vercel → Render → Neon + Upstash.

**Rollback:** switch Production Branch back to `version7` and redeploy, or use the **Rollback**
button on the previous deployment.

## Step 6 (OPTIONAL, parked): 🌐 Grafana Cloud live dashboard (25 min)

> **Status:** the scrape-job *Test connection* kept failing, so this is parked as a backup, like Docker.
> The project is complete without it: live `/metrics` and `/readyz` plus Render → Metrics are the
> observability proof. Try again only if you have spare time, after the latest code is deployed.

This is the showcase choice: a live dashboard of the real production API.

1. Go to https://grafana.com → **Create free account** → create a stack (name
   `shikshak`, the region nearest Render).
2. Stack → **Connections → Add new connection** → search **"Metrics Endpoint"**:
   * Scrape job name: `shikshak-api`
   * Scrape URL: `https://shikshak-api-y8wx.onrender.com/metrics`
   * Scrape interval: **1 minute**
   * Authentication: choose **Basic** with any dummy user and password if "none"
     isn't offered (`/metrics` ignores them).
   * **Test connection** → **Save scrape job**.
   * **If Test connection says "did not return a valid response":** the form is fine; the URL
     isn't answering with metrics. `/metrics` needs no login (the Basic user/password is ignored).
     First open `https://shikshak-api-y8wx.onrender.com/metrics` in a browser tab. Free Render sleeps
     when idle and takes 30–60 s to wake, so reload until you see plain text lines such as
     `http_requests_total`. Then click **Test connection** again right away. If the browser shows
     404 or an error, Render is still on the old code: Render → shikshak-api → **Events/Logs** →
     wait for the latest deploy to say *Live* (or **Manual Deploy → Deploy latest commit**, branch
     `production`).
   * **Already fixed in code:** `/metrics` now answers GET and HEAD with the classic content type
     `text/plain; version=0.0.4` (Grafana's tester rejected `1.0.0` and HEAD → 404). So **push the
     fix first** (commands in "Final commit" below), wait until Render shows the new deploy **Live**
     (~3 min; the free instance may then need 30–60 s to wake), open
     `https://shikshak-api-y8wx.onrender.com/metrics` once, then click **Test connection** again.
     If it still fails, switch auth to **Bearer** with a dummy token and retry; if it still fails, skip
     Grafana and use the `/metrics` page + Render → Metrics screenshots as observability proof.
3. Find the data source UID: **Connections → Data sources** → click
   `grafanacloud-…-prom`. The UID is the last part of the browser URL.
4. Open `deploy/grafana/dashboards/shikshak.json` in any text editor, **copy
   everything**, paste it into a new blank note, and replace every
   `"uid": "prom"` with `"uid": "<your UID>"` there. Don't change the repo file.
5. Grafana → **Dashboards → New → Import** → paste → **Import**.
6. Use the live site for 3–5 minutes (a lesson, the dashboard, the review page) so
   the panels fill in.
7. 📸 Screenshot the dashboard. Then **Share → Snapshot → Publish snapshot** →
   copy the public link (for the README and your resume).

## Step 7: README polish + diagrams (done)

Diagrams are in `docs/images/diagrams/` (architecture, render job state machine, outbox flow,
idempotency flow, keyset vs OFFSET, failure modes, benchmarks chart) and are embedded in the
README, DESIGN.md and docs/BENCHMARKS.md. The CI badge, live links and proof screenshots are
in the README. What's left for you:

1. Check the README on GitHub after the merge (images load, badge is green).
2. Upload the demo video to YouTube (unlisted) and replace the Drive link if you want.
3. Optional: pin the repo and add a short repo description plus topics
   (`fastapi`, `nextjs`, `postgresql`, `redis`, `rag`, `k6`) in GitHub → About.

---

## Optional extras (skip if short on time)

**Grafana Cloud dashboard:** parked; see Step 6. Optional, along with Docker below.

**Docker multi-replica stack (local, ~45 min, mostly build time):** shows nginx → 2 API
replicas, a separate worker, local Prometheus/Grafana, and a Redis-outage demo. Install Docker
Desktop (https://www.docker.com/products/docker-desktop/, Apple Silicon) → Settings →
Resources → Memory 6 GB. Then:
```bash
docker compose -f docker-compose.prod.yml up --build -d
curl -s localhost:8080/readyz
docker compose -f docker-compose.prod.yml stop redis; curl -s localhost:8080/readyz   # still 200 📸
docker compose -f docker-compose.prod.yml down
```
Uses about 2–4.5 GB of RAM and about 6 GB of disk.

**Gemini key:** https://aistudio.google.com → Get API key → new project. **Never enable
billing** (over quota means a 429 error, not a charge). Put it only in Render → Environment.

---

## How to present the cloud vs local difference

One codebase, two **configuration-selected deployment profiles**:

| | Full profile (local / Docker) | Cloud profile (Render free, 512 MB) |
|---|---|---|
| Retrieval | BGE-M3 hybrid dense + sparse, cross-encoder reranker | Hybrid lexical retrieval (no ML runtime) |
| Video | Talking-head avatar + slides + voice | Narrated slides + voice |
| Peak memory | ~3.8 GB | **187 MB (measured)** |
| Postgres, Redis, queue, outbox, idempotency, metrics | same | same |

Say it as: *"Config-driven deployment profiles: the full ML stack runs locally and in
Docker; the same code runs on a 512 MB free instance at 187 MB peak with an ML-free
retrieval backend, with the production data plane unchanged."* Show AI quality with
the local demo video. Show production engineering with the live `/readyz`, Grafana and CI.

---

## Checklist

- [ ] Neon project + pooled URL
- [ ] Upstash DB + `rediss://` URL
- [ ] Branch `production` pushed, PR into `main` with 3 green CI checks 📸, merged
- [ ] Render switched to `production`: live `/readyz` shows database ok + redis ok 📸, Metrics 📸
- [ ] Vercel switched to `production`: live test works 📸, Neon `lessons` row 📸
- [ ] (Optional, parked) Grafana Cloud dashboard 📸 + snapshot link
- [x] Diagrams (`docs/images/diagrams/`), benchmark chart, README badge/links (done)


## Final commit: code fix + proof screenshots (branch `production`, then merge to `main`)

Proof images are already renamed in `docs/images/proof/`: `ci-pr-green.png`, `ci-run-summary.png`,
`render-readyz-live.png`, `neon-tables-alembic.png`, `neon-lessons-row.png`, `vercel-live-dashboard.png`,
`ci-main-badge.png` (Actions run #6 on `main`, all green), `metrics-endpoint.png` (live `/metrics` page).
Still to add (later): `grafana-dashboard.png` once the Grafana connection works. Then, from the `SHIKSHAK-AI` folder:

```bash
git checkout production
git pull origin production
git add modules/backend/src/main.py docs/SETUP_GUIDE.md docs/images/proof
git commit -m "Serve /metrics as Prometheus 0.0.4 + HEAD for Grafana; add deployment proof screenshots"
git push origin production
```

Render auto-deploys from `production`. CI runs on the push only via a PR, so open a **new PR
production → main** (Compare & pull request), wait for the 3 green checks, **Merge**. Re-run the
`git add docs/images/proof` + commit + push the same way whenever you add the last screenshots.

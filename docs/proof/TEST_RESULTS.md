# Test results

Run on 2026-12-22/23. Apple M5, 16 GB RAM, macOS, Python 3.12. `GEMINI_API_KEY` empty
in every run (no paid APIs).

| Suite | Command | Result |
|---|---|---|
| Whole repo (SQLite) | `pytest -q` | **789 passed, 1 skipped** (3 min 33 s) |
| Backend on real **PostgreSQL 16** | `python scripts/run_tests_postgres.py` | **265 passed** (1 min 2 s), stable across repeated runs |
| Fault injection (inside both runs above) | `pytest modules/backend/tests/fault` | 4/4: SIGKILLed worker recovered, API stays up with Redis down, 0 missed events across forced reconnects |
| Migrations (Postgres) | `alembic upgrade head && alembic check && alembic downgrade base && alembic upgrade head` | clean, no drift |
| API contract | `python scripts/openapi_contract.py check` | no breaking changes |
| Frontend | `pnpm typecheck && pnpm lint && pnpm build` | clean (21 routes) |
| **Browser E2E** (Playwright, Chromium, real backend + Next.js) | `python scripts/e2e_next_frontend.py --shots=docs/images/proof/e2e` | **ALL CHECKS PASSED** in 200 s. Log: [data/e2e_playwright.log](data/e2e_playwright.log). Screenshots: [../images/proof/e2e/](../images/proof/e2e/) |

The skipped test (`test_migrations`) needs Postgres. It runs and passes in the
Postgres suite, so every test ran at least once.

## What the browser E2E covers

Landing page with the English ↔ Hindi switch → sign-up with the on-screen OTP → lesson
planned → video **pauses at checkpoints** and **can't be seeked past** → a right answer resumes
the video → 4 wrong answers re-explain, then **escalate** (video stops, controls removed,
still paused after reopening) → review a saved video → practice with instant
feedback → slide-to-skip → rewatch an earlier concept → profile avatar and photo
upload → a student is refused at the staff door → a bad staff code is refused → teacher sign-up →
all 7 admin tabs load → the escalation appears in the mentor inbox. No WebSocket drops,
page errors or server tracebacks.

Run stats: 5 checkpoints paused, 5 answers graded, 4 re-explanations, seek blocked,
escalation raised.

## Notes from the E2E run (for the team)

1. **The E2E script has stale UI labels.** The landing headline changed to "Everyone's
   learning AI…" and the admin "Learners" tab was renamed "Users". The run above used a
   copy of the script with those two strings updated; the app itself is fine. To fix it in the repo,
   edit line ~153 (`"didn't understand"` → `"learning AI"`) and the two
   `"Learners"` tab names (→ `"Users"`) in `scripts/e2e_next_frontend.py`.
2. **A guardrails false positive (real product bug, pre-existing).** With
   `GUARDRAILS_ENABLED=true`, the safety classifier labels the answers **"no idea"** and
   **"I don't know"** as `self_harm` (and "nothing" as `abusive_language`). A learner
   who doesn't know an answer gets a support message instead of a grade, and the
   answer is refused. The E2E above ran with `GUARDRAILS_ENABLED=false` for this reason.
   Fix: allow-list common "don't know" answers before the classifier, or raise
   its threshold for the `learner_message` context, and add a regression test.

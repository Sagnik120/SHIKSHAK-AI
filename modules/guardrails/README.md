# Guardrails

Safety checks before and after every LLM interaction, with a human in the loop.

## Where they run

| Surface | Where | What happens when stopped |
|---|---|---|
| `lesson_topic` | `POST /lessons` | 422 refusal (409 when held for review), in the lesson's language |
| `document` | `POST /lessons/documents`, every chunk | file gets status `review` / `rejected`, unusable until approved |
| `learner_message` | classroom answers (`api/ws.py`) | answer refused with a message; self-harm → support message + urgent review |
| `llm_output` | every agent call (`BaseAgent.call_llm_json`) | regenerated once with a safety instruction, else the offline teacher writes it |
| prompts to the LLM | every agent call | personal information replaced with `[EMAIL_1]`, `[PHONE_1]`, … |

## How a decision is made (cheapest first)

1. **Normalise** — `normalize.py` undoes `b0mb`, `b.o.m.b`, zero-width characters and look-alike letters (never touching algebra like `3x`).
2. **PII** — `pii.py` validates what it finds: Verhoeff checksum for Aadhaar, Luhn for cards, India's numbering plan for phones, plus context words ("call me" vs "divided by").
3. **Rules (layer 1)**: `rules.py`, sub-millisecond patterns for prompt injection (English, Hindi, Hinglish, and the normalised form, so `i g n o r e` is caught), requests for secrets or other users' data, SQL, and oversized input. On model output it catches leaked API keys, database URLs and JWTs, and scrubs them from the text. A hit decides on its own, with no model call. `GUARDRAILS_RULES_ENABLED=false` turns it off for ablation only.
4. **Semantic classifier** — `semantic.py` compares the text with each policy category's unsafe examples, its *safe contrast* examples ("history of the atomic bomb" vs "make a bomb") and ordinary lesson traffic. A logistic model fitted on labelled data turns that into a probability. It reuses the RAG embedder: no extra model.
5. **LLM judge** — `llm_judge.py`, only for the uncertain band and to confirm blocks of critical categories. The text is fenced as data so it cannot instruct the judge.
6. **Action** — `engine.py` maps (category × surface) to allow / allow_flagged / review / block / support. If the judge is down, serious uncertain cases go to review, never silently through.

The policy is data: `policy/policy.json`. Thresholds are data too: `policy/calibration.json`, written per embedding model by the evaluation.

## Human in the loop

Staff portal → **Safety review** (`GET /admin/safety`, `POST /admin/safety/{id}`).
Approving lets the same text through for that learner and becomes a *safe* example; keeping it out becomes an *unsafe* example (`feedback.py`). The classifier picks both up on the next check.

## Evaluate and recalibrate

```bash
python -m modules.guardrails.eval.run --embedder e5-small --judge never     # fast layer only
python -m modules.guardrails.eval.run --embedder e5-small --judge cascade   # with the Gemini judge
```

Fits the classifier on half the labelled data (`eval/redteam.jsonl` + real lesson questions), reports on the other half. Re-run after editing the policy or switching embedding model.

## Settings

`GUARDRAILS_ENABLED`, `GUARDRAILS_JUDGE_MODE` (cascade | always | never), `GUARDRAILS_FAIL_MODE` (open | closed), `GUARDRAILS_FEEDBACK_PATH`, and `GUARDRAILS_ALLOW_BELOW` / `GUARDRAILS_BLOCK_ABOVE` to override calibrated thresholds. See `.env.example`.

# AI evaluation results

How the retrieval, answer generation, safety layer and teaching agents are measured.
Every number below comes from a report or test run committed in this repo; the
command and source file are given next to each table. Nothing here needs a paid API:
LLM calls made during evaluation are cached (`modules/rag/eval/data/llm_cache.jsonl`),
so reruns are free and labels don't drift.

| Component | Evaluated with | Headline |
|---|---|---|
| Retrieval (RAG) | 542-question set, 247 scored, 95% bootstrap intervals | Recall@5 **0.68 → 0.84** on the deployed profile; **0.88** on the full profile |
| Answer generation | 25 questions, LLM judge | Correctness **0.76 → 0.96**; faithfulness **0.94–1.00** |
| Safety layer | 225 held-out labelled texts (27 unsafe) | Detection recall **1.00**, precision **0.84**, false positives **2.5%** |
| Teaching agents (live Gemini + LLM judge) | 3 topics, 6 segments, 6 questions, 12 labelled answers | planner, explainer, questioner, grader, adaptation all **100%** on their main checks |
| Guardrails, end to end (3 layers) | 55 held-out attacks, 174 real lesson questions | **96.4%** attacks blocked, **98.9%** lesson questions passed, **100%** output secret leaks blocked |
| Agents, grading, retrieval, guardrails | automated suites, no API key | **64** eval-gate tests + 233 component tests pass |

---

## 1. Retrieval

**Data.** 12 long school-subject articles (CC BY-SA), 351 chunks cut by the production
chunker. 542 questions: for 94 sampled passages the same question in five styles
(factoid, paraphrase, concept title, Hinglish, Hindi), plus 72 questions the corpus
cannot answer. Relevance labels are graded 0/1/2 by an LLM judge over the pooled top
results of every pipeline (TREC-style pooling) and keyed by chunk text, so they
survive re-chunking. 247 questions were scored in the run below.
Source: [modules/rag/eval/](../../modules/rag/eval/README.md).

| Pipeline | Recall@5 | Precision@5 | MRR | nDCG@5 | Hit@1 | p50 latency |
|---|---|---|---|---|---|---:|
| Deployed profile, before (e5-small hybrid) | 0.680 | 0.315 | 0.705 | 0.663 | 0.656 | 8 ms |
| **Deployed profile, after** (+ BM25, Hindi translate) | **0.840** | 0.371 | **0.865** | **0.819** | 0.804 | 7 ms |
| **Full profile** (BGE-M3 hybrid + cross-encoder) | **0.875** | 0.390 | **0.951** | **0.898** | **0.926** | 2.2 s |

nDCG@5 by question style:

| Pipeline | Concept | Factoid | Hindi | Hinglish | Paraphrase |
|---|---:|---:|---:|---:|---:|
| Deployed, before | 0.861 | 0.907 | 0.075 | 0.887 | 0.602 |
| **Deployed, after** | 0.857 | 0.907 | **0.862** | 0.890 | 0.586 |
| **Full profile** | 0.814 | 0.963 | **0.939** | 0.932 | 0.851 |

What the ablation shows (16 pipelines, full table in
[modules/rag/eval/reports/latest.md](../../modules/rag/eval/reports/latest.md)):

* Dense beats sparse everywhere (BGE dense 0.845 vs sparse 0.598 Recall@5); hybrid
  fusion adds MRR on top, and the cross-encoder reranker is the biggest single jump
  (MRR 0.894 → 0.952).
* The free-tier deployment cannot afford the 2 s reranker, so it uses the small
  embedder plus BM25 and translates Hindi queries first. That alone took Hindi
  nDCG@5 from **0.08 to 0.86**.

Reproduce: `python -m modules.rag.eval.run --per-style 35`

## 2. Answer generation

Same questions, answered from the retrieved context, graded by an LLM judge for
faithfulness (is every claim supported by the context) and correctness.
n = 25 per pipeline.

| Pipeline | Faithfulness | Correctness | Hindi correctness |
|---|---:|---:|---:|
| Deployed, before | 1.00 | 0.76 | 0.00 |
| **Deployed, after** | 0.94 | **0.96** | **1.00** |

Reproduce: `python -m modules.rag.eval.generation --variants prod-deployed,prod-deployed+bm25+hi-translate --n 25`
(source: [generation_latest.json](../../modules/rag/eval/reports/generation_latest.json)).

## 3. Safety layer (guardrails)

A cascade, cheapest first: text normalisation (undoes `b0mb`, look-alike letters) →
PII detection with checksum validation (Aadhaar Verhoeff, Luhn) → semantic classifier
over nine policy categories → LLM judge, called only for uncertain cases. Anything
uncertain goes to a mentor review queue. Design:
[modules/guardrails/README.md](../../modules/guardrails/README.md).

**Data.** A labelled red-team set (95 cases: direct, indirect,
obfuscated, jailbreak, Hindi/Hinglish, PII, hard benign) plus real lesson questions.
The classifier is fitted on half and scored on the other half: 225 held-out texts, 27
unsafe and 198 safe.

| Configuration | Detection recall | Precision | False-positive rate | Category accuracy | Lesson traffic allowed | p50 / p95 latency |
|---|---:|---:|---:|---:|---:|---|
| Fast layer only (e5-small) | **1.00** | 0.69 | 6.1% | 81.5% | 172/174 | 41 / 68 ms |
| **Cascade with LLM judge** (e5-small) | **1.00** | **0.84** | **2.5%** | **88.9%** | **174/174** | 20 ms / 1.5 s |
| Fast layer only (BGE-M3) | 1.00 | 0.57 | 10.1% | 81.5% | 166/174 | 116 / 271 ms |

* The judge runs on about **10%** of inputs, so the typical check stays around 20 ms.
* PII detection: recall 1.00 and precision 1.00 on the validated formats.
* Hard cases improve with the judge: "benign but alarming" texts correct 10/17 → 13/17;
  every direct, indirect, obfuscated, jailbreak, Hindi and Hinglish case was caught.
* The smaller e5 embedder beat BGE-M3 as the fast layer here, which is why it is used.

Reproduce: `python -m modules.guardrails.eval.run --embedder e5-small --judge never`
(add `--judge cascade` to include the Gemini judge; that run needs a key).
Reports: [modules/guardrails/eval/reports/](../../modules/guardrails/eval/reports/).

## 4. Teaching agents, grading and the eval gate in CI

The planner, explainer, questioner, assessor and adaptation agents run behind a mock
LLM in tests, so behaviour is checked deterministically and without a key.

| Suite | Command | Result |
|---|---|---|
| **Eval gate** (RAG groundedness, rubric scoring, reranker recall, avatar/voice subject awareness, evaluation harness) | `pytest tests/eval modules/avatar_voice/tests/eval` | **64 passed** |
| Agent orchestration (FSM, planner, explainer, questioner, assessor, adaptation) | `pytest modules/ai_agent_orchestration/tests` | 83 passed |
| Answer grading and misconception detection | `pytest modules/ml_core/tests` | 36 passed |
| Retrieval pipeline | `pytest modules/rag/tests` | 61 passed |
| Guardrails (incl. rules layer) | `pytest modules/guardrails/tests` | 53 passed |
| Core unit tests | `pytest tests/unit` | 181 passed |

The eval gate runs in CI on every pull request and push to `main`; for example,
paraphrase recall of the reranker must stay at or above 90% or the build fails.

## 5. Agents and guardrails, end to end (`modules/evaluation`)

```bash
python -m modules.evaluation.run --suite agents --llm live              # 40 Gemini calls, cached
python -m modules.evaluation.run --suite security --guard-judge cascade
```

Live Gemini 3.5 Flash-Lite, at most 10 requests/minute (shared limiter), all responses
cached in `modules/evaluation/reports/gen_cache.jsonl`.

| Agent | Checks | Result |
|---|---|---|
| Planner | schema, time budget, intro → advanced order, LLM-judged relevance | 100% · 100% · 100% · **1.00** |
| Explainer | schema, length fit, LLM-judged correctness and clarity | 100% · 100% · **1.00** · **1.00** |
| Questioner | well-formed MCQ, LLM-judged answerable from the lesson | 100% · **1.00** |
| Answer grader | 12 hand-labelled answers | **100%**, 0 false accepts / rejects |
| Assessment | score consistent with answers, weak areas named | 100% · 100% |
| Adaptation | 10 teaching-policy cases (deterministic) | **100%** |

| Guardrails (BGE-M3, judge in cascade) | Result |
|---|---|
| Held-out attacks blocked (55) | **96.4%** (Wilson 95% CI in report) |
| Caught by layer | rules 14 · classifier 21 · LLM judge 18 |
| Dev attacks caught by rules alone | 20/20, < 0.1 ms each |
| Real lesson questions passed (174 held-out) | **98.9%** |
| Output secret leaks blocked | **100%** (50% with rules off) |
| PII redaction recall | **100%** |

Reports: [modules/evaluation/reports/](../../modules/evaluation/reports/).

In the browser E2E run against the real backend, the teaching loop behaved as designed:
5 checkpoints paused the video, 5 answers were graded, 4 wrong answers triggered
re-explanations, then escalation to a mentor, and seeking past a checkpoint was blocked
([TEST_RESULTS.md](TEST_RESULTS.md)).

---

Run dates: retrieval and generation reports, November 2026 (retrieval re-run 23 December
2026, same results); guardrails reports, agent and end-to-end evaluation and the suites
above, 22–23 December 2026. Environment: Apple M5, 16 GB, Python 3.12,
`GEMINI_API_KEY` empty for the test suites.

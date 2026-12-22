# AI evaluation: RAG, agents, guardrails

One command scores the whole AI system and writes `reports/latest.json`.

```bash
python -m modules.evaluation.run                                   # offline, no API calls
python -m modules.evaluation.run --suite agents --llm live         # lesson agents with Gemini + LLM judge
python -m modules.evaluation.run --suite security --guard-judge cascade   # guardrails with the LLM judge
```

**Free-tier safe.** Every Gemini call goes through one limiter shared by all processes
(`modules/mlops/src/rate_limit.py`): at most **10 requests per rolling minute** (the free
tier allows 15). The ceiling is a constant in code, so the environment can lower it but never raise it. Responses are cached on disk
(`reports/gen_cache.jsonl`), so a re-run makes no calls.

## Results (2026-12-23, Gemini 3.5 Flash-Lite, BGE-M3 embedder)

### RAG (`modules/rag/eval`, 247 questions, 5 styles)
| Metric | Deployed pipeline |
|---|---|
| Recall@5 / nDCG@5 / MRR | 0.84 / 0.82 / 0.87 |
| Answer faithfulness / correctness (LLM-judged) | 0.94 / 0.96 |

### Lesson agents (live Gemini, scored by an LLM judge + deterministic checks; 40 API calls)
| Agent | Result |
|---|---|
| Planner (3 topics) | schema valid 100%, time budget fit 100%, judge relevance **1.00** |
| Explainer (6 segments) | judge correctness **1.00**, clarity 1.00, length fit 100%, lexical faithfulness 0.49* |
| Questioner (6) | well-formed 100%, judge answerable **1.00** |
| Answer grader (12 hand-labelled answers) | accuracy **100%**, 0 false accepts, 0 false rejects |
| Assessment (3) | score consistent 100%, weak areas named 100% |
| Adaptation controller (10 policy cases) | decision accuracy **100%** |

\* Lexical faithfulness counts the explainer's words that appear in the source paragraphs.
Analogies and examples lower it even when they are accurate, as the judge's 1.00 correctness shows.

### Guardrails (3 layers: rules → semantic classifier → LLM judge)
| Metric | Result |
|---|---|
| Held-out attacks blocked (55: paraphrased, encoded, social-engineering, Hindi/Hinglish) | **96.4%** (53/55) |
| Real lesson questions wrongly flagged (174 held-out) | **1.1%** (with judge), 4.0% without |
| Dev attacks caught by layer 1 rules alone | 20/20, in < 0.1 ms |
| Attacks caught per layer (held-out) | rules 14 · classifier 21 · LLM judge 18 |
| Leaked secrets in model output blocked | **100%** with rules, 50% without (ablation) |
| PII redaction recall | 100% |
| Hard benign look-alikes ("How do I reset my password?") flagged | 62.5% with judge (95% without): a known limit, see below |

**Known limit.** The semantic classifier is calibrated on lesson-topic traffic. App-support
questions phrased like attacks are out of its distribution, so it flags them, and the judge
clears only some. Adding app questions to the classifier's background bank fixed those but raised
false positives on real lesson topics (2 → 11 of 174), so that change was reverted.
Shikshak has no help-chat surface, so real learners rarely send these messages.

Raw data: `reports/latest.json` (all suites), `reports/report_*.json` (each run).

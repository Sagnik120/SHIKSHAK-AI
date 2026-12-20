# RAG evaluation

Measures retrieval (Recall@k, Precision@k, MRR, nDCG@k, Hit@k), whether the
pipeline correctly declines questions a document cannot answer, and answer
quality (faithfulness, correctness).

## Data

- **Knowledge base** (`data/corpus/`): 12 long school-subject Wikipedia articles (CC BY-SA 4.0), 351 chunks with the production chunker. One article = one document, as in the app.
- **Questions** (`data/queries.jsonl`): 542. For 94 sampled passages, the same question in 5 styles: factoid, paraphrase (deliberately different words), lesson-concept title, Hinglish, Hindi. Plus 72 the document cannot answer (same subject, and other subjects).
- **Relevance labels** (`data/qrels.jsonl`): graded 0/1/2 by an LLM judge over the pooled top results of every pipeline (TREC-style pooling), keyed by chunk *text*, so they survive re-chunking.

All LLM calls are cached in `data/llm_cache.jsonl`: re-runs are free and labels never drift.

## Run

```bash
python -m modules.rag.eval.run --per-style 35          # retrieval metrics -> reports/latest.md
python -m modules.rag.eval.generation --variants prod-deployed,prod-deployed+bm25+hi-translate --n 25
```

Variants live in `variants.py`. Rankings are cached in `data/runs/`.
The evaluation shares the app's Gemini key: `EVAL_LLM_BUDGET` (default 250 calls)
keeps it from using up the free tier's 500 requests a day.

## Results (Nov 2026, 247 scored questions, 95% bootstrap intervals in reports/latest.md)

| Pipeline | Recall@5 | MRR | nDCG@5 | Hindi nDCG@5 | Answer correctness |
|---|---|---|---|---|---|
| Deployed profile before (e5-small) | 0.68 | 0.71 | 0.66 | 0.08 | 0.76 |
| **Deployed profile after** (+BM25, translate Hindi) | **0.84** | **0.87** | **0.82** | **0.86** | **0.96** |
| Full profile (BGE-M3 + cross-encoder) | 0.88 | 0.95 | 0.90 | 0.94 | – |

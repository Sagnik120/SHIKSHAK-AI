"""Run the retrieval evaluation.

    python -m modules.rag.eval.run                    # the standard variant set
    python -m modules.rag.eval.run --variants prod-deployed,prod-full
    python -m modules.rag.eval.run --limit 120        # quick smoke run

Steps: rank every question with every variant -> pool the top 10 of all
variants -> judge unjudged (question, chunk) pairs -> score -> write
reports/<timestamp>.json and reports/latest.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from dataclasses import asdict
from collections import defaultdict
from pathlib import Path
from typing import Dict, List

from modules.rag.eval import judge
from modules.rag.eval.corpus import load
from modules.rag.eval.dataset import load_queries
from modules.rag.eval.metrics import Ranked, by_style, summarize
from modules.rag.eval.pipelines import Index, Retrieval, Variant, run_all
from modules.rag.eval.variants import VARIANTS

REPORTS = Path(__file__).resolve().parent / "reports"
RUNS = Path(__file__).resolve().parent / "data" / "runs"


def _cached_run(v: Variant, items, index_for) -> List[Retrieval]:
    """Rankings for a variant, saved per (variant, question set) so an interrupted
    or repeated evaluation never re-ranks what it already has."""
    sig = hashlib.sha1(json.dumps([v.name, v.embedder, v.sparse, v.mode, v.rerank, v.pool, v.production, items]).encode()).hexdigest()[:12]
    path = RUNS / f"{v.name.replace(':', '_').replace('+', '-')}_{sig}.json"
    if path.exists():
        return [Retrieval(**r) for r in json.loads(path.read_text())]
    res = run_all(v, index_for(v.embedder, v.sparse), items)
    RUNS.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([asdict(r) for r in res]))
    return res


def _fmt(ci) -> str:
    mean, lo, hi = ci
    return f"{mean:.3f} ({lo:.2f}–{hi:.2f})"


def main(argv=None) -> Dict[str, dict]:
    ap = argparse.ArgumentParser()
    ap.add_argument("--variants", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-judge", action="store_true", help="score with existing labels only")
    ap.add_argument("--per-style", type=int, default=0, help="stratified sample: answerable questions per style")
    args = ap.parse_args(argv)

    docs = load()
    queries = load_queries()
    if args.limit:
        queries = queries[:: max(1, len(queries) // args.limit)]
    if args.per_style:
        import random
        rng = random.Random(5)
        styles = sorted({q.style for q in queries if q.answerable})
        keep = {q.qid for s in styles for q in rng.sample([q for q in queries if q.style == s], min(args.per_style, sum(q.style == s for q in queries)))}
    else:
        keep = {q.qid for q in queries}
    # Rank everything (rankings are cached per full question set); judge and score the sample.
    scored = lambda q: q.qid in keep or not q.answerable
    chosen = [v for v in VARIANTS() if not args.variants or v.name in args.variants.split(",")]

    indexes: Dict[str, Index] = {}
    runs: Dict[str, List[Retrieval]] = {}
    items = [(q.document_id, q.query) for q in queries]
    def index_for(embedder: str, sparse: str = "tfidf") -> Index:
        key = f"{embedder}/{sparse}"
        if key not in indexes:
            t = time.time()
            indexes[key] = Index(docs, embedder, sparse)
            print(f"indexed with {key} in {time.time() - t:.0f}s", flush=True)
        return indexes[key]

    for v in chosen:
        t = time.time()
        runs[v.name] = _cached_run(v, items, index_for)
        print(f"ran {v.name:28s} {time.time() - t:6.0f}s", flush=True)

    # Chunk text for every chunk id (same parser for all embedders, so any index will do).
    text = dict(next(iter(indexes.values())).text if indexes else index_for("lexical").text)

    if not args.no_judge:
        pool = defaultdict(set)
        for res in runs.values():
            for q, r in zip(queries, res):
                if q.answerable and q.qid in keep:   # unanswerable ones are scored on rejection, not relevance
                    pool[q.query].update(text[c] for c in r.chunk_ids[:5])
        from modules.rag.eval.llm import BudgetExceeded
        try:
            new = judge.judge_pool((q, sorted(ts)) for q, ts in pool.items())
            print(f"judged {new} new (question, chunk) pairs")
        except BudgetExceeded as e:
            print(f"stopped judging: {e}. Scoring with the labels so far; re-run later to finish.")

    # Every relevant chunk known for a question, across all variants' pools.
    known: Dict[str, Dict[str, int]] = defaultdict(dict)
    for res in runs.values():
        for q, r in zip(queries, res):
            for c in r.chunk_ids:
                g = judge.grade(q.query, text[c])
                if g:
                    known[q.qid][judge.key(q.query, text[c])] = g

    report = {}
    for v in chosen:
        rows = [Ranked(q.qid, q.style, q.answerable, [judge.grade(q.query, text[c]) for c in r.chunk_ids],
                       list(known[q.qid].values()), r.sufficient, r.latency_ms)
                for q, r in zip(queries, runs[v.name]) if scored(q)]
        report[v.name] = {"variant": {"embedder": v.embedder, "sparse": v.sparse, "mode": v.mode, "rerank": v.rerank, "pool": v.pool,
                                      "production": v.production, "notes": v.notes},
                          "metrics": summarize(rows), "ndcg@5_by_style": by_style(rows, "ndcg", 5)}

    REPORTS.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    (REPORTS / f"{stamp}.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    md = _markdown(report, sum(1 for q in queries if scored(q)))
    (REPORTS / "latest.md").write_text(md, encoding="utf-8")
    print(md)
    for ix in indexes.values():
        ix.close()
    return report


def _markdown(report: Dict[str, dict], n: int) -> str:
    cols = ["recall@5", "precision@5", "mrr", "ndcg@5", "hit@1", "oos_rejection_rate", "false_rejection_rate"]
    lines = [f"# RAG retrieval evaluation ({n} questions)", "",
             "Mean with 95% bootstrap interval. Ranking metrics over answerable questions; rejection over all.", "",
             "| variant | " + " | ".join(cols) + " | p50 ms |", "|---|" + "---|" * (len(cols) + 1)]
    for name, r in report.items():
        m = r["metrics"]
        lines.append(f"| {name} | " + " | ".join(_fmt(m[c]) if c in m else "–" for c in cols) + f" | {m.get('latency_p50_ms', 0):.0f} |")
    styles = sorted({s for r in report.values() for s in r["ndcg@5_by_style"]})
    lines += ["", "## nDCG@5 by question style", "", "| variant | " + " | ".join(styles) + " |", "|---|" + "---|" * len(styles)]
    for name, r in report.items():
        lines.append(f"| {name} | " + " | ".join(f"{r['ndcg@5_by_style'].get(s, 0):.3f}" for s in styles) + " |")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()

"""B3: retrieval latency with and without the shared retrieval cache.

    python bench/rag_cache_bench.py --queries 400 --repeat 0.4            # lexical (offline, fast)
    EMBEDDING_BACKEND=e5 python bench/rag_cache_bench.py ...               # real embeddings (free, downloads a model)

Ingests a synthetic course document, then replays a query mix where a
fraction `--repeat` of the questions were asked before (popular questions in a
class), first with caching disabled, then enabled. Reports p50/p95 and the
hit rate. No LLM is called: this isolates retrieval (embed + BM25 + rerank).

Read the output carefully: with a 40% repeat mix, ~57% of requests are
first-time questions (misses), so the OVERALL p50/p95 are miss latencies and a
cache cannot move them. What it moves is the latency of *repeated* questions,
the mean, and the retrieval work (and, in production, the reranker/LLM calls
that hang off it). The report separates those on purpose.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("EMBEDDING_BACKEND", "lexical")
os.environ.setdefault("RERANKER_ENABLED", "false")
os.environ.setdefault("RAG_TRANSLATE_QUERIES", "off")
os.environ.setdefault("CHROMA_PERSIST_DIR", tempfile.mkdtemp(prefix="rag_bench_chroma_"))

TOPICS = ["gradient descent", "backpropagation", "attention", "transformers", "overfitting",
          "regularization", "convolution", "embeddings", "tokenization", "loss functions",
          "batch normalization", "dropout", "learning rate", "softmax", "cross entropy"]


def _doc(path: Path) -> None:
    rng = random.Random(3)
    lines = ["# Synthetic AI course notes", ""]
    for t in TOPICS:
        lines += [f"## {t.title()}", ""]
        for k in range(12):
            lines.append(f"{t.capitalize()} note {k}: " + " ".join(
                rng.choice(["model", "weights", "gradient", "data", "training", "layer", "signal", "error",
                            "update", "probability", "vector", "token", "loss", t]) for _ in range(40)) + ".")
        lines.append("")
    path.write_text("\n".join(lines))


def _pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queries", type=int, default=400)
    ap.add_argument("--repeat", type=float, default=0.4, help="fraction of queries that repeat an earlier one")
    args = ap.parse_args()

    from modules.backend.src.integrations.rag_cache import SharedRetrievalCache
    from modules.rag.src.service import RAGService

    work = Path(tempfile.mkdtemp(prefix="rag_bench_"))
    doc = work / "course.md"
    _doc(doc)
    rag = RAGService()
    parsed = rag.ingest_document(doc.read_bytes(), "course.md", "text/markdown", document_id="bench-doc")
    doc_id = parsed.document_id

    rng = random.Random(11)
    asked: list[str] = []
    mix: list[str] = []
    for i in range(args.queries):
        if asked and rng.random() < args.repeat:
            mix.append(rng.choice(asked))
        else:
            q = f"Explain {rng.choice(TOPICS)} in the context of {rng.choice(TOPICS)} (q{i})"
            asked.append(q)
            mix.append(q)

    class NoCache:
        def get(self, *_a, **_k):
            return None

        def put(self, *_a, **_k):
            pass

        def invalidate(self, *_a, **_k):
            pass

    real_retrieve = rag.retriever.retrieve
    counter = {"n": 0}

    def counted(*a, **k):
        counter["n"] += 1
        return real_retrieve(*a, **k)

    rag.retriever.retrieve = counted
    seen_before = []
    first = set()
    for q in mix:
        seen_before.append(q in first)
        first.add(q)

    results = {}
    for label, cache in (("no_cache", NoCache()), ("shared_cache", SharedRetrievalCache())):
        rag.set_retrieval_cache(cache)
        counter["n"] = 0
        times = []
        for q in mix:
            t0 = time.perf_counter()
            rag.retrieve_context(doc_id, q, top_k=4)
            times.append((time.perf_counter() - t0) * 1000)
        repeats = [t for t, rep in zip(times, seen_before) if rep]
        results[label] = {
            "all_p50_ms": round(statistics.median(times), 3),
            "all_p95_ms": round(_pct(times, 95), 3),
            "all_mean_ms": round(statistics.fmean(times), 3),
            "repeated_p50_ms": round(statistics.median(repeats), 3) if repeats else None,
            "repeated_p95_ms": round(_pct(repeats, 95), 3) if repeats else None,
            "retrievals_executed": counter["n"],
            "total_retrieval_ms": round(sum(times), 1),
            "n": len(times),
        }
    unique = len(set(mix))
    results["hit_rate"] = round(1 - unique / len(mix), 3)
    results["retrieval_work_saved_pct"] = round(
        100 * (1 - results["shared_cache"]["retrievals_executed"] / results["no_cache"]["retrievals_executed"]), 1)
    results["setup"] = {"queries": len(mix), "repeat_fraction": args.repeat,
                        "embedding_backend": os.environ["EMBEDDING_BACKEND"],
                        "reranker": os.environ["RERANKER_ENABLED"],
                        "cache_backend": "redis" if os.getenv("REDIS_URL") else "in-process"}
    print(json.dumps(results, indent=2))
    dest = ROOT / "bench" / "results"
    dest.mkdir(exist_ok=True)
    (dest / "B3_rag_cache.json").write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()

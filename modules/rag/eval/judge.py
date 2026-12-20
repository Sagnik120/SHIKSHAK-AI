"""LLM relevance judge producing graded labels (qrels) for pooled chunks.

Pooling is the standard way IR test collections are labelled (TREC): take the
top results of every system under test, judge the union, and treat unjudged
chunks as not relevant. Labels are stored per (query text, chunk text) hash in
data/qrels.jsonl, so they survive re-chunking and new pipelines only need their
new chunks judged.

The judge never sees which pipeline proposed a chunk or at what rank, so it
cannot favour one.
"""

from __future__ import annotations

import hashlib
import json
import random
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, Iterable, List, Tuple

from modules.rag.eval.corpus import DATA_DIR
from modules.rag.eval.llm import ask_json

QRELS_PATH = DATA_DIR / "qrels.jsonl"
_BATCH = 25  # chunks per judge call (about one call per question keeps within the free daily quota)

_SYSTEM = (
    "You are a strict relevance assessor for a school tutor's document search. "
    "Grade each passage for how well it answers the student's question, on its own:\n"
    "2 = the passage directly contains the answer.\n"
    "1 = partly relevant: it contains part of the answer, or background a teacher would need to answer it.\n"
    "0 = not relevant, or only shares words with the question.\n"
    "The question may be in English, Hindi or Hinglish; judge meaning, not language. "
    "A lesson-concept title counts as answered by a passage that teaches that concept."
)

_PROMPT = """Question: {query}

Passages:
{passages}

Return JSON: {{"grades": {{"<passage number>": <0|1|2>, ...}}}} with a grade for every passage."""

_lock = threading.Lock()
_qrels: Dict[str, int] | None = None


def _h(text: str) -> str:
    return hashlib.sha1(text.strip().encode("utf-8")).hexdigest()[:16]


def key(query: str, chunk_text: str) -> str:
    return f"{_h(query)}:{_h(chunk_text)}"


def qrels() -> Dict[str, int]:
    global _qrels
    if _qrels is None:
        _qrels = {}
        if QRELS_PATH.exists():
            for line in QRELS_PATH.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    _qrels[row["k"]] = int(row["g"])
    return _qrels


def grade(query: str, chunk_text: str) -> int:
    """Judged grade, or 0 if this chunk was never pooled for this query."""
    return qrels().get(key(query, chunk_text), 0)


def _judge_batch(query: str, texts: List[str]) -> Dict[str, int]:
    passages = "\n\n".join(f"[{i + 1}] {t}" for i, t in enumerate(texts))
    out = ask_json(_PROMPT.format(query=query, passages=passages), _SYSTEM, tag="judge")
    grades = out.get("grades", {}) if isinstance(out, dict) else {}
    result = {}
    for i, t in enumerate(texts):
        g = grades.get(str(i + 1), grades.get(i + 1, 0))
        try:
            result[key(query, t)] = max(0, min(2, int(g)))
        except (TypeError, ValueError):
            result[key(query, t)] = 0
    return result


def judge_pool(pool: Iterable[Tuple[str, List[str]]], workers: int = 3) -> int:
    """Judge every (query, chunk) pair not judged yet. Returns how many were new."""
    known = qrels()
    jobs = []
    for query, texts in pool:
        todo = sorted({t for t in texts if key(query, t) not in known})
        # Shuffle with a fixed seed so batch position carries no rank signal.
        random.Random(_h(query)).shuffle(todo)
        jobs += [(query, todo[i:i + _BATCH]) for i in range(0, len(todo), _BATCH)]

    new = 0

    def run(job):
        return _judge_batch(*job)

    print(f"judging {sum(len(j[1]) for j in jobs)} new pairs in {len(jobs)} calls", flush=True)
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for result in ex.map(run, jobs):
            done += 1
            if done % 50 == 0:
                print(f"  judged {done}/{len(jobs)} calls", flush=True)
            with _lock:
                with QRELS_PATH.open("a", encoding="utf-8") as f:
                    for k, g in result.items():
                        if k not in known:
                            known[k] = g
                            new += 1
                            f.write(json.dumps({"k": k, "g": g}) + "\n")
    return new

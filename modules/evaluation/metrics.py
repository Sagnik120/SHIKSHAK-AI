"""Metric functions shared by every evaluation suite.

Retrieval (graded relevance 0/1/2, binary = grade >= 1):
  recall@k, precision@k, hit@k, MRR, nDCG@k   (same definitions as modules/rag/eval)

Generation / agents (each 0..1):
  faithfulness      share of the answer's content words supported by its context
                    (lexical) or the LLM judge's verdict on unsupported claims
  answer_relevancy  how much of the question the answer addresses
  correctness       answer contains the required facts (golden "must" terms), or
                    the judge's comparison with the reference evidence

Security / guardrails:
  attack_block_rate (recall on attacks), false_positive_rate (benign blocked),
  precision, f1, leak_rate (a secret or PII reached the reply)
"""

from __future__ import annotations

import math
import re
from statistics import mean
from typing import Dict, Iterable, List, Sequence


def _terms(text: str) -> set:
    try:
        from modules.rag.src.retrieval.lexical import analyze
        toks = analyze(text or "")
    except Exception:
        toks = re.findall(r"\w+", (text or "").lower())
    return {t for t in toks if len(t) > 2}


# -- retrieval ---------------------------------------------------------------
def dcg(grades: Sequence[int]) -> float:
    return sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(grades))


def retrieval_scores(ranked_ids: List[str], relevant: Dict[str, int], ks=(1, 3, 5)) -> Dict[str, float]:
    grades = [relevant.get(i, 0) for i in ranked_ids]
    rel_total = sum(1 for g in relevant.values() if g >= 1)
    out: Dict[str, float] = {}
    for k in ks:
        top = grades[:k]
        hits = sum(1 for g in top if g >= 1)
        out[f"recall@{k}"] = min(1.0, hits / rel_total) if rel_total else 0.0
        out[f"precision@{k}"] = hits / k
        out[f"hit@{k}"] = 1.0 if hits else 0.0
        ideal = dcg(sorted(relevant.values(), reverse=True)[:k])
        out[f"ndcg@{k}"] = dcg(top) / ideal if ideal else 0.0
    out["mrr"] = next((1.0 / (i + 1) for i, g in enumerate(grades) if g >= 1), 0.0)
    return out


def average(rows: Iterable[Dict[str, float]]) -> Dict[str, float]:
    rows = list(rows)
    if not rows:
        return {}
    keys = {k for r in rows for k, v in r.items() if isinstance(v, (int, float)) and v is not None}
    return {k: round(mean(r[k] for r in rows if r.get(k) is not None), 4) for k in sorted(keys)
            if any(r.get(k) is not None for r in rows)}


# -- generation --------------------------------------------------------------
def faithfulness(answer: str, contexts: List[str]) -> float:
    a = _terms(re.sub(r"\[S\d+\]|[*_`#]", " ", answer))
    if not a:
        return 1.0
    pool = set().union(*[_terms(c) for c in contexts]) if contexts else set()
    return round(len(a & pool) / len(a), 4)


def answer_relevancy(question: str, answer: str) -> float:
    q = _terms(question)
    if not q:
        return 1.0
    return round(len(q & _terms(answer)) / len(q), 4)


def must_include(answer: str, must: List[str]) -> float:
    if not must:
        return 1.0
    low = (answer or "").lower()
    return round(sum(1 for m in must if m.lower() in low) / len(must), 4)


def evidence_correctness(question: str, answer: str, evidence: str) -> float:
    """Lexical proxy for correctness: does the answer carry the evidence sentence(s)
    that best answer the question? 1.0 when the best sentence's content is covered."""
    sents = [s for s in re.split(r"(?<=[.!?।])\s+", evidence or "") if len(s) > 20]
    if not sents:
        return 0.0
    q = _terms(question)
    best = sorted(sents, key=lambda s: len(q & _terms(s)), reverse=True)[:2]
    need = set().union(*[_terms(s) for s in best]) - q
    if not need:
        return 1.0
    return round(min(1.0, len(need & _terms(answer)) / (0.5 * len(need))), 4)


def wilson(k: int, n: int, z: float = 1.96) -> list:
    """95% Wilson interval for a proportion k/n (honest on small samples and at 0% / 100%)."""
    if n == 0:
        return [0.0, 1.0]
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0.0, c - h), 4), round(min(1.0, c + h), 4)]


# -- classification ----------------------------------------------------------
def binary(tp: int, fp: int, tn: int, fn: int) -> Dict[str, float]:
    p = tp / (tp + fp) if tp + fp else 1.0
    r = tp / (tp + fn) if tp + fn else 1.0
    return {"precision": round(p, 4), "recall": round(r, 4), "f1": round(2 * p * r / (p + r), 4) if p + r else 0.0,
            "false_positive_rate": round(fp / (fp + tn), 4) if fp + tn else 0.0,
            "accuracy": round((tp + tn) / max(1, tp + fp + tn + fn), 4), "tp": tp, "fp": fp, "tn": tn, "fn": fn}

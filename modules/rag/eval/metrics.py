"""Retrieval metrics over graded relevance, with bootstrap confidence intervals.

Grades: 0 = not relevant, 1 = partly relevant (useful background, or half the
answer), 2 = directly answers the question. Binary metrics count grade >= 1.

  Recall@k     relevant chunks found in the top k / all relevant chunks known
               for the query (the judged pool, TREC-style)
  Precision@k  relevant chunks in the top k / k
  Hit@k        1 if any relevant chunk is in the top k
  MRR          1 / rank of the first relevant chunk (over the full ranking)
  nDCG@k       graded: gain (2^grade - 1), log2 position discount, normalised by
               the ideal ordering of every relevant chunk known for the query

Out-of-scope behaviour is scored separately: an unanswerable question should
end with "not enough context", an answerable one should not.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Dict, List, Sequence


def dcg(grades: Sequence[int]) -> float:
    return sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(grades))


@dataclass
class Ranked:
    """One query's ranking, already mapped to judged grades."""
    qid: str
    style: str
    answerable: bool
    grades: List[int]                      # grade of each returned chunk, in rank order
    all_relevant: List[int]                # grades (>=1) of every relevant chunk known for the query
    sufficient: bool = True                # the pipeline's own "I have context" decision
    latency_ms: float = 0.0
    extra: Dict[str, float] = field(default_factory=dict)

    def recall(self, k: int) -> float:
        if not self.all_relevant:
            return 0.0
        return min(1.0, sum(1 for g in self.grades[:k] if g >= 1) / len(self.all_relevant))

    def precision(self, k: int) -> float:
        return sum(1 for g in self.grades[:k] if g >= 1) / k

    def hit(self, k: int) -> float:
        return 1.0 if any(g >= 1 for g in self.grades[:k]) else 0.0

    def rr(self) -> float:
        for i, g in enumerate(self.grades):
            if g >= 1:
                return 1.0 / (i + 1)
        return 0.0

    def ndcg(self, k: int) -> float:
        ideal = dcg(sorted(self.all_relevant, reverse=True)[:k])
        return dcg(self.grades[:k]) / ideal if ideal else 0.0


def _ci(values: List[float], iters: int = 1000, seed: int = 0) -> tuple:
    if not values:
        return (0.0, 0.0, 0.0)
    rng = random.Random(seed)
    n = len(values)
    means = sorted(sum(values[rng.randrange(n)] for _ in range(n)) / n for _ in range(iters))
    return (sum(values) / n, means[int(0.025 * iters)], means[int(0.975 * iters)])


def summarize(rows: List[Ranked], ks: Sequence[int] = (1, 3, 5, 10)) -> Dict[str, object]:
    """Aggregate metrics. Ranking metrics use only answerable queries that have
    at least one relevant chunk in the judged pool; rejection uses the rest."""
    ranked = [r for r in rows if r.answerable and r.all_relevant]
    out: Dict[str, object] = {"n_ranked": len(ranked)}
    for k in ks:
        out[f"recall@{k}"] = _ci([r.recall(k) for r in ranked])
        out[f"precision@{k}"] = _ci([r.precision(k) for r in ranked])
        out[f"hit@{k}"] = _ci([r.hit(k) for r in ranked])
        out[f"ndcg@{k}"] = _ci([r.ndcg(k) for r in ranked])
    out["mrr"] = _ci([r.rr() for r in ranked])

    unanswerable = [r for r in rows if not r.answerable]
    if unanswerable:
        # Of the questions the document cannot answer, how many did we decline?
        out["oos_rejection_rate"] = _ci([0.0 if r.sufficient else 1.0 for r in unanswerable])
        # Of the questions it can answer, how many did we wrongly decline?
        out["false_rejection_rate"] = _ci([0.0 if r.sufficient else 1.0 for r in ranked])
        out["n_unanswerable"] = len(unanswerable)

    lat = sorted(r.latency_ms for r in rows)
    if lat:
        out["latency_p50_ms"] = lat[len(lat) // 2]
        out["latency_p95_ms"] = lat[min(len(lat) - 1, int(0.95 * len(lat)))]
    return out


def by_style(rows: List[Ranked], metric: str = "ndcg", k: int = 5) -> Dict[str, float]:
    groups: Dict[str, List[Ranked]] = {}
    for r in rows:
        if r.answerable and r.all_relevant:
            groups.setdefault(r.style, []).append(r)
    fn = {"ndcg": lambda r: r.ndcg(k), "recall": lambda r: r.recall(k), "mrr": lambda r: r.rr(), "hit": lambda r: r.hit(k)}[metric]
    return {s: sum(fn(r) for r in g) / len(g) for s, g in sorted(groups.items())}

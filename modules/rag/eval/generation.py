"""End-to-end check: does better retrieval give better *answers*?

For a stratified sample of answerable questions, each pipeline's top 5 chunks
are given to the LLM with the project's grounding rule (answer only from the
context, say so if it is not there). A judge then scores, per answer:

  faithfulness  share of the answer's claims supported by the retrieved context
                (1 - hallucination rate); an honest "not in the notes" counts as faithful
  correctness   does it actually answer the question, per the source passage
                the question was written from (0 = wrong/missing, 0.5 = partial, 1 = correct)

    python -m modules.rag.eval.generation --variants prod-deployed,e5:hybrid-bm25+rewrite --n 60
"""

from __future__ import annotations

import argparse
import json
import random
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List

from modules.rag.eval.corpus import load
from modules.rag.eval.dataset import load_queries
from modules.rag.eval.llm import ask_json
from modules.rag.eval.pipelines import Index, run
from modules.rag.eval.variants import VARIANTS

REPORTS = Path(__file__).resolve().parent / "reports"

_ANSWER = """Answer the student's question using ONLY the context below. If the context does not
contain the answer, say "This isn't covered in your notes." Answer in 2-4 sentences, in the
language of the question.

Question: {q}

Context:
{ctx}

Return JSON: {{"answer": "..."}}"""

_JUDGE = """Evaluate a tutor's answer.

Question: {q}
Source passage the question was written from (ground truth): {evidence}
Context the tutor was given:
{ctx}
Tutor's answer: {a}

1. List the factual claims in the answer. For each, is it supported by the CONTEXT? (An answer
   that only says the information is not in the notes has no claims.)
2. Correctness against the SOURCE PASSAGE: 1 = correct and complete, 0.5 = partly, 0 = wrong or no answer.
Return JSON: {{"claims": <int>, "supported": <int>, "correctness": <0|0.5|1>}}"""


def main(argv=None) -> Dict[str, dict]:
    ap = argparse.ArgumentParser()
    ap.add_argument("--variants", required=True)
    ap.add_argument("--n", type=int, default=60)
    args = ap.parse_args(argv)

    names = args.variants.split(",")
    chosen = [v for v in VARIANTS() if v.name in names]
    qs = [q for q in load_queries() if q.answerable]
    rng = random.Random(11)
    by_style: Dict[str, list] = {}
    for q in qs:
        by_style.setdefault(q.style, []).append(q)
    sample = [q for s in sorted(by_style) for q in rng.sample(by_style[s], max(1, args.n // len(by_style)))]

    docs = load()
    indexes: Dict[str, Index] = {}
    report = {}
    for v in chosen:
        key = f"{v.embedder}/{v.sparse}"
        if key not in indexes:
            indexes[key] = Index(docs, v.embedder, v.sparse)
        ix = indexes[key]
        contexts = [[ix.text[c] for c in run(v, ix, q.document_id, q.query).chunk_ids[:5]] for q in sample]

        def score(pair):
            q, ctx = pair
            block = "\n\n".join(f"[{i + 1}] {t}" for i, t in enumerate(ctx)) or "(nothing retrieved)"
            ans = ask_json(_ANSWER.format(q=q.query, ctx=block), tag="gen-answer").get("answer", "")
            j = ask_json(_JUDGE.format(q=q.query, evidence=q.evidence, ctx=block, a=ans), tag="gen-judge")
            if isinstance(j, list):
                j = j[0] if j and isinstance(j[0], dict) else {}
            count = lambda v: len(v) if isinstance(v, list) else int(v or 0)
            claims = max(0, count(j.get("claims", 0)))
            faithful = 1.0 if claims == 0 else min(1.0, count(j.get("supported", 0)) / claims)
            return {"style": q.style, "faithfulness": faithful, "correctness": float(j.get("correctness", 0) or 0)}

        with ThreadPoolExecutor(max_workers=3) as ex:
            rows = list(ex.map(score, zip(sample, contexts)))
        styles = sorted({r["style"] for r in rows})
        report[v.name] = {
            "n": len(rows),
            "faithfulness": round(sum(r["faithfulness"] for r in rows) / len(rows), 3),
            "correctness": round(sum(r["correctness"] for r in rows) / len(rows), 3),
            "correctness_by_style": {s: round(sum(r["correctness"] for r in rows if r["style"] == s) /
                                              max(1, sum(r["style"] == s for r in rows)), 3) for s in styles},
        }
        print(v.name, json.dumps(report[v.name], ensure_ascii=False), flush=True)

    REPORTS.mkdir(exist_ok=True)
    (REPORTS / "generation_latest.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    for ix in indexes.values():
        ix.close()
    return report


if __name__ == "__main__":
    main()

"""Build the evaluation question set from the knowledge base.

Passages are sampled from the raw article text (paragraph boundaries), never
from the pipeline's chunks, so the question set does not depend on — or favour —
any chunking configuration. For each passage the LLM writes the same question in
the five forms real traffic takes:

  factoid     a student's direct question
  paraphrase  the same question avoiding the passage's own key words (tests
              semantic matching rather than keyword overlap)
  concept     a lesson-plan concept title — what the planner actually sends
  hinglish    Hindi in Latin script, as many learners type
  hindi       Devanagari

Two kinds of questions the document cannot answer test the "not in your
notes" path:
  oos_same    same subject, deliberately not covered by this article
  oos_cross   a question generated for a different subject's article

Relevance is not decided here. It is judged later, per retrieved chunk, by
judge.py (graded 0/1/2), so the labels hold for any chunking or pipeline.
"""

from __future__ import annotations

import json
import random
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import List, Optional

from modules.rag.eval.corpus import CorpusDoc, DATA_DIR, load
from modules.rag.eval.llm import ask_json

QUERIES_PATH = DATA_DIR / "queries.jsonl"
STYLES = ("factoid", "paraphrase", "concept", "hinglish", "hindi")
PASSAGES_PER_DOC = 8
SEED = 7


@dataclass
class EvalQuery:
    qid: str
    document_id: str
    style: str
    query: str
    evidence: str = ""            # the passage the question was written from ("" for out-of-scope)
    answerable: bool = True
    note: str = ""


_GEN_SYSTEM = (
    "You write evaluation questions for a school tutoring app's document search. "
    "Questions must be answerable from the given passage alone, specific enough that a "
    "different paragraph of the same article would NOT answer them, and natural for a "
    "secondary-school student. Never copy a full sentence from the passage."
)

_GEN_PROMPT = """Article: {title}

Passage:
\"\"\"{passage}\"\"\"

Write one question about the most important fact in this passage, in five forms.
Return JSON with exactly these keys:
- "factoid": the question as a student would type it in English.
- "paraphrase": the same question, avoiding the passage's distinctive words (use synonyms or a description instead).
- "concept": a short lesson-plan concept title (4-9 words) for the idea this passage teaches.
- "hinglish": the question in Hinglish (Hindi written in Latin script, technical terms may stay English).
- "hindi": the question in Hindi (Devanagari script).
"""

_OOS_PROMPT = """Article: {title} (subject: {subject})

The article's section headings are:
{headings}

Write {n} questions a student studying {subject} might ask that this article does NOT
answer at all (a related topic it never covers, not a detail it mentions in passing).
Return JSON: {{"questions": ["...", ...]}}"""


def _paragraphs(text: str) -> List[str]:
    paras = [re.sub(r"\s+", " ", p).strip() for p in text.split("\n\n")]
    # Teachable prose only: headings and stubby lines are not passages.
    return [p for p in paras if 50 <= len(p.split()) <= 220]


def _sample(doc: CorpusDoc, rng: random.Random) -> List[str]:
    paras = _paragraphs(doc.text)
    if len(paras) <= PASSAGES_PER_DOC:
        return paras
    # Stratified across the article so questions are not all from the intro.
    step = len(paras) / PASSAGES_PER_DOC
    return [paras[int(i * step + rng.random() * step)] for i in range(PASSAGES_PER_DOC)]


def _headings(text: str) -> str:
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    heads = [l for l in lines if len(l.split()) <= 6 and not l.endswith(".")]
    return "\n".join(f"- {h}" for h in heads[:40])


def build(rebuild: bool = False) -> List[EvalQuery]:
    if QUERIES_PATH.exists() and not rebuild:
        return load_queries()

    docs = load()
    rng = random.Random(SEED)
    jobs = [(d, i, p) for d in docs for i, p in enumerate(_sample(d, rng))]

    def gen(job):
        d, i, passage = job
        out = ask_json(_GEN_PROMPT.format(title=d.title, passage=passage), _GEN_SYSTEM, tag="gen")
        return [EvalQuery(f"{d.document_id}:{i}:{s}", d.document_id, s, str(out[s]).strip(), passage)
                for s in STYLES if str(out.get(s, "")).strip()]

    def oos(d: CorpusDoc):
        out = ask_json(_OOS_PROMPT.format(title=d.title, subject=d.subject, headings=_headings(d.text), n=3), tag="oos")
        return [EvalQuery(f"{d.document_id}:oos_same:{j}", d.document_id, "oos_same", q.strip(), answerable=False)
                for j, q in enumerate(out.get("questions", [])[:3]) if q.strip()]

    with ThreadPoolExecutor(max_workers=3) as pool:
        queries = [q for batch in pool.map(gen, jobs) for q in batch]
        queries += [q for batch in pool.map(oos, docs) for q in batch]

    # Cross-subject: ask each article another subject's factoid questions.
    by_doc = {d.document_id: [q for q in queries if q.document_id == d.document_id and q.style == "factoid"] for d in docs}
    for d in docs:
        others = [q for o in docs if o.subject != d.subject for q in by_doc[o.document_id]]
        for j, q in enumerate(rng.sample(others, 3)):
            queries.append(EvalQuery(f"{d.document_id}:oos_cross:{j}", d.document_id, "oos_cross", q.query,
                                     answerable=False, note=f"from {q.document_id}"))

    QUERIES_PATH.write_text("\n".join(json.dumps(asdict(q), ensure_ascii=False) for q in queries) + "\n", encoding="utf-8")
    return queries


def load_queries(path: Optional[Path] = None) -> List[EvalQuery]:
    rows = (path or QUERIES_PATH).read_text(encoding="utf-8").splitlines()
    return [EvalQuery(**json.loads(r)) for r in rows if r.strip()]


if __name__ == "__main__":
    qs = build(rebuild=True)
    from collections import Counter
    print(len(qs), "queries", dict(Counter(q.style for q in qs)))

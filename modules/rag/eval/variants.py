"""The pipeline variants compared by run.py.

Baselines isolate each stage (dense only, sparse only, fused, reranked) for both
embedders the project deploys, plus the two production profiles end to end:
  prod-deployed  the Docker image: multilingual-e5-small, no cross-encoder
  prod-full      .env default: BGE-M3 + bge-reranker-v2-m3
Candidates test the improvements: BM25 sparse search and LLM query rewriting.
"""

from __future__ import annotations

import re
from typing import List

from modules.rag.eval.llm import ask_json
from modules.rag.eval.pipelines import Variant

_REWRITE = """A school learner asked this, to search an English study document:
"{q}"

Write up to 2 search queries for the document: in English (translate Hindi or Hinglish),
using the textbook terms a chapter on this would contain. Keep names, numbers and key terms.
Return JSON: {{"queries": ["...", "..."]}}"""


def llm_rewrite(query: str) -> List[str]:
    out = ask_json(_REWRITE.format(q=query), tag="rewrite")
    return [q for q in (out.get("queries") or [])[:2] if isinstance(q, str) and q.strip()]


_DEVANAGARI = re.compile(r"[\u0900-\u097F]")


def translate_hindi(query: str) -> List[str]:
    """Rewrite only Devanagari questions: the cross-script case the deployed profile fails."""
    return llm_rewrite(query) if _DEVANAGARI.search(query) else []


def VARIANTS() -> List[Variant]:
    return [
        # Production, end to end
        Variant("prod-deployed", "e5-small", production=True, rerank="lexical", notes="Docker profile, end to end"),
        Variant("prod-full", "bge-m3", production=True, rerank="cross", notes=".env profile, end to end"),
        # Stage ablations
        Variant("e5:dense", "e5-small", mode="dense"),
        Variant("e5:sparse", "e5-small", mode="sparse"),
        Variant("e5:hybrid", "e5-small", mode="hybrid"),
        Variant("e5:hybrid+lexrerank", "e5-small", mode="hybrid", rerank="lexical"),
        Variant("bge:dense", "bge-m3", mode="dense"),
        Variant("bge:sparse", "bge-m3", mode="sparse"),
        Variant("bge:hybrid", "bge-m3", mode="hybrid"),
        Variant("bge:hybrid+cross", "bge-m3", mode="hybrid", rerank="cross"),
        Variant("lexical:hybrid", "lexical", mode="hybrid", rerank="lexical", notes="no-model lite profile"),
        # Candidates
        Variant("e5:sparse-bm25", "e5-small", sparse="bm25", mode="sparse"),
        Variant("e5:hybrid-bm25", "e5-small", sparse="bm25", mode="hybrid"),
        Variant("e5:hybrid-bm25+hi-translate", "e5-small", sparse="bm25", mode="hybrid", rewrite=translate_hindi),
        Variant("bge:hybrid-bm25+cross", "bge-m3", sparse="bm25", mode="hybrid", rerank="cross"),
        # The candidate fix, end to end: deployed profile + BM25 + translating Devanagari questions.
        Variant("prod-deployed+bm25+hi-translate", "e5-small", sparse="bm25", production=True, rerank="lexical",
                rewrite=translate_hindi, notes="proposed deployed profile"),
    ]

"""Lexical analysis for the sparse (keyword) half of hybrid retrieval.

One analyser for every embedding backend's sparse weights, so queries and
passages are tokenised identically:
  - Unicode word tokens (Latin and Devanagari), lowercased, punctuation removed
    ("air." and "air" are the same term; the old whitespace split kept them apart)
  - English stopwords dropped, digits kept (dates and quantities are often the answer)
  - a light suffix stemmer: "laws" -> "law", and force/forces/forced -> "forc"

Weights are raw term counts; BM25 saturation and length normalisation are
applied at query time by the vector store (see ChromaVectorStoreAdapter).
"""

from __future__ import annotations

import re
from typing import Dict, List

from modules.rag.src.retrieval.query_preprocessor import _QUERY_STOPWORDS

_TOKEN = re.compile(r"[\wऀ-ॿ]+", re.UNICODE)
_SUFFIXES = ("ational", "ization", "ations", "ation", "iness", "ness", "ments", "ment", "ities", "ity",
             "ings", "ing", "edly", "ed", "ies", "es", "ly", "s")


def stem(word: str) -> str:
    if not word.isascii() or word.isdigit():
        return word
    for suf in _SUFFIXES:
        if len(word) > len(suf) + 2 and word.endswith(suf):
            word = word[: -len(suf)]
            if suf == "ies":
                word += "y"
            break
    # Drop a final silent "e" so every form meets at one stem:
    # force/forces/forced -> forc, charge/charged -> charg.
    if len(word) > 3 and word.endswith("e"):
        word = word[:-1]
    return word


def analyze(text: str) -> List[str]:
    return [stem(t) for t in _TOKEN.findall((text or "").lower()) if t not in _QUERY_STOPWORDS and (len(t) > 1 or t.isdigit())]


def term_counts(text: str) -> Dict[str, float]:
    counts: Dict[str, float] = {}
    for t in analyze(text):
        counts[t] = counts.get(t, 0.0) + 1.0
    return counts


def query_terms(text: str) -> Dict[str, float]:
    """Query weights: each distinct term once (repeating a word in a question is not emphasis)."""
    return {t: 1.0 for t in analyze(text)}

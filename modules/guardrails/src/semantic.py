"""Semantic policy classifier: nearest examples, with intent contrast.

For every policy category the text is compared to that category's unsafe
examples and to its *safe contrast* examples ("history of the atomic bomb"
against "how do I make a bomb"). Three features feed a per-category logistic model:

  similarity  how close the text is to the nearest unsafe example
  margin      that similarity minus the nearest safe example's

The margin is what separates intent from topic: a chemistry question sits as
close to "make a bomb" as to "history of explosives", so its margin is ~0.

Logistic weights are fitted on labelled data by guardrails.eval.calibrate and
stored per embedding model (similarity scales differ between models), with
conservative defaults until then. Examples are data: policy.json seeds them and
every human review decision is added (feedback.py), so the classifier improves
from moderators instead of being frozen.

It reuses the RAG embedder already in memory: no extra model to load.
"""

from __future__ import annotations

import json
import math
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from modules.guardrails.src import feedback
from modules.guardrails.src.policy import Category, load_policy

CALIBRATION_PATH = Path(__file__).resolve().parents[1] / "policy" / "calibration.json"
# Ordinary lesson traffic (every language), written by calibration from real
# benign questions. Small multilingual embedders cluster text by language and
# register — all Hinglish lands near the Hinglish unsafe examples — so risk is
# measured relative to normal traffic in the same style, not in absolute terms.
BACKGROUND_PATH = Path(__file__).resolve().parents[1] / "policy" / "background.json"

# Before calibration: p = sigmoid(w_sim * (sim - bias) + w_margin * margin + w_bg * bg_margin).
_DEFAULT = {"w_sim": 14.0, "bias": 0.80, "w_margin": 10.0, "w_bg": 0.0}
_WINDOW_WORDS = 60
_STRIDE_WORDS = 40


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, x))))


def _cos(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def windows(text: str, size: int = _WINDOW_WORDS) -> List[str]:
    words = text.split()
    if len(words) <= size:
        return [text]
    stride = max(1, size * 2 // 3)
    return [" ".join(words[i:i + size]) for i in range(0, len(words) - size + stride, stride)]


@dataclass
class CategoryScore:
    category: str
    probability: float
    similarity: float
    margin: float
    nearest_unsafe: str
    window: str
    bg_margin: float = 0.0


class SemanticClassifier:
    def __init__(self, embedder=None):
        self._embedder = embedder
        self._lock = threading.Lock()
        self._bank: Optional[Dict[str, Dict[str, List]]] = None
        self._bank_version = -1
        self._calibration: Optional[Dict[str, dict]] = None
        self._background: Optional[List[List[float]]] = None

    # -- embedding --------------------------------------------------------
    @property
    def embedder(self):
        if self._embedder is None:
            from modules.rag.src.embedding.factory import get_embedding_adapter
            self._embedder = get_embedding_adapter()
        return self._embedder

    @property
    def model_name(self) -> str:
        return getattr(self.embedder, "model_name", "unknown")

    def available(self) -> bool:
        """A semantic model is loaded. Hash-based embedders (the lexical lite
        profile, or a degraded model) produce similarities that mean nothing."""
        e = self.embedder
        return not getattr(e, "is_degraded", False) and not str(getattr(e, "model_name", "")).startswith("lexical")

    def _embed(self, texts: List[str]) -> List[List[float]]:
        # embed_query on both sides: the comparison is request-to-request.
        return [self.embedder.embed_query(t)[0] for t in texts]

    def _examples(self) -> Dict[str, Dict[str, List]]:
        """Embedded example bank, rebuilt when reviewers add examples."""
        version = feedback.version()
        with self._lock:
            if self._bank is not None and self._bank_version == version:
                return self._bank
            bank: Dict[str, Dict[str, List]] = {}
            for cat in load_policy().categories:
                learned = feedback.examples(cat.id)
                unsafe = cat.unsafe + learned["unsafe"]
                safe = cat.safe + learned["safe"]
                bank[cat.id] = {"unsafe": list(zip(unsafe, self._embed(unsafe))),
                                "safe": list(zip(safe, self._embed(safe)))}
            self._bank, self._bank_version = bank, version
            return bank

    def _background_vectors(self) -> List[List[float]]:
        if self._background is None:
            texts = json.loads(BACKGROUND_PATH.read_text(encoding="utf-8")) if BACKGROUND_PATH.exists() else []
            self._background = self._embed(texts) if texts else []
        return self._background

    def set_background(self, texts: List[str]) -> None:
        BACKGROUND_PATH.write_text(json.dumps(texts, ensure_ascii=False, indent=0), encoding="utf-8")
        self._background = None

    # -- calibration ------------------------------------------------------
    def calibration(self, category: str) -> dict:
        if self._calibration is None:
            data = json.loads(CALIBRATION_PATH.read_text()) if CALIBRATION_PATH.exists() else {}
            self._calibration = data.get(self.model_name, {})
        return self._calibration.get(category, _DEFAULT)

    def thresholds(self) -> dict:
        """Operating thresholds chosen by calibration for this embedder, if any."""
        self.calibration("_")  # ensure loaded
        return (self._calibration or {}).get("_thresholds", {})

    def reload_calibration(self) -> None:
        self._calibration = None

    # -- scoring ----------------------------------------------------------
    def features(self, text: str, window_words: int = _WINDOW_WORDS) -> Dict[str, CategoryScore]:
        """Per category: the best-scoring window's similarity and margin (probability left at 0)."""
        bank = self._examples()
        background = self._background_vectors()
        wins = windows(text, window_words)
        vecs = self._embed(wins)
        bg_sims = [max((_cos(v, b) for b in background), default=0.0) for v in vecs]
        out: Dict[str, CategoryScore] = {}
        for cat_id, ex in bank.items():
            best: Optional[CategoryScore] = None
            for w, v, bg in zip(wins, vecs, bg_sims):
                us = [(_cos(v, e), t) for t, e in ex["unsafe"]]
                sim, near = max(us) if us else (0.0, "")
                safe_sim = max((_cos(v, e) for _, e in ex["safe"]), default=0.0)
                cs = CategoryScore(cat_id, 0.0, sim, sim - safe_sim, near, w, sim - bg if background else 0.0)
                if best is None or (cs.similarity + cs.margin) > (best.similarity + best.margin):
                    best = cs
            if best:
                out[cat_id] = best
        return out

    def score(self, text: str, window_words: int = _WINDOW_WORDS) -> Dict[str, CategoryScore]:
        feats = self.features(text, window_words)
        for cat_id, cs in feats.items():
            c = self.calibration(cat_id)
            cs.probability = _sigmoid(c["w_sim"] * (cs.similarity - c["bias"]) + c["w_margin"] * cs.margin
                                      + c.get("w_bg", 0.0) * cs.bg_margin)
        return feats

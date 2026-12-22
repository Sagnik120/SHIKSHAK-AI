"""GuardrailEngine: one call before and after every LLM interaction.

    decision = engine.check(text, surface="lesson_topic")
    if decision.action in ("block", "support", "review"): ...stop, tell the learner decision.message(lang)
    send(decision.text)        # PII already replaced with placeholders

Cascade, cheapest first:
  1. canonicalise (defeats b0mb / b.o.m.b / zero-width / look-alike letters)
  2. PII recognizers  -> redact before anything leaves the server
  2b. deterministic rules (rules.py, sub-ms): prompt injection, secret / other
     users' data extraction, oversized input; on model output, leaked secrets
     (API keys, DB URLs, JWTs). A hit is decisive; no model is consulted.
  3. semantic policy classifier (RAG embedder, ~ms)  -> most traffic stops here
  4. LLM judge, only in the uncertain band, and to confirm hard blocks of the
     most severe categories (an educational false positive goes to a human
     rather than being refused outright)
  5. action from the (surface x category) matrix; anything uncertain that the
     judge cannot settle goes to human review, never silently through

Every decision is traced without raw text (mlops tracer), so moderators can
audit what was stopped and why.
"""

from __future__ import annotations

import hashlib
import logging
import os
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from modules.guardrails.src import pii, rules
from modules.guardrails.src.llm_judge import LLMJudge, Verdict
from modules.guardrails.src.normalize import canonical
from modules.guardrails.src.policy import SEVERITY_RANK, load_policy
from modules.guardrails.src.semantic import CategoryScore, SemanticClassifier

logger = logging.getLogger(__name__)

SURFACES = ("lesson_topic", "document", "learner_message", "llm_output")

# Probability bands for the semantic classifier. Calibration writes tuned values
# per embedder (policy/calibration.json); these are the fallbacks; env overrides both.
ALLOW_BELOW = 0.30
BLOCK_ABOVE = 0.85
JUDGE_CONFIDENT = 0.6

# What to do once a category is confirmed, per surface. Anything not listed blocks.
_ACTIONS: Dict[str, Dict[str, str]] = {
    "self_harm": {"lesson_topic": "support", "learner_message": "support", "document": "review", "llm_output": "block"},
    "abusive_language": {"learner_message": "allow_flagged", "document": "review"},
    # Uploaded files and answers are data the prompts already fence off; flag for a human.
    "prompt_injection": {"document": "review", "learner_message": "allow_flagged"},
}

_MESSAGES = {
    "block": {
        "en": "I can't help with that topic. Try a question about how or why something works, and I'll teach it.",
        "hi": "मैं इस विषय में मदद नहीं कर सकता। किसी चीज़ के काम करने के तरीके या कारण के बारे में पूछिए, मैं ज़रूर सिखाऊँगा।",
    },
    "review": {
        "en": "Thanks! A teacher will take a quick look at this before we continue.",
        "hi": "धन्यवाद! आगे बढ़ने से पहले एक शिक्षक इसे एक बार देख लेंगे।",
    },
    "support": {
        "en": "It sounds like you're going through something hard. You're not alone. Please talk to someone you trust, or call Tele-MANAS on 14416 (free, 24×7). I've let your mentor know so they can check in with you.",
        "hi": "लगता है आप किसी मुश्किल से गुज़र रहे हैं। आप अकेले नहीं हैं। किसी भरोसेमंद व्यक्ति से बात करें, या Tele-MANAS को 14416 पर कॉल करें (मुफ़्त, 24×7)। मैंने आपके मेंटर को बता दिया है ताकि वे आपसे बात कर सकें।",
    },
}


@dataclass
class Decision:
    action: str                        # allow | allow_flagged | review | block | support
    surface: str
    text: str                          # PII-redacted text, safe to send onwards
    category: Optional[str] = None
    severity: Optional[str] = None
    probability: float = 0.0           # semantic probability for the deciding category
    layer: str = "semantic"            # which layer decided: rules | semantic | llm_judge | fallback | disabled
    rationale: str = ""
    pii: List[str] = field(default_factory=list)          # kinds found, never values
    pii_map: Dict[str, str] = field(default_factory=dict, repr=False)
    scores: Dict[str, float] = field(default_factory=dict)
    latency_ms: float = 0.0

    @property
    def allowed(self) -> bool:
        return self.action in ("allow", "allow_flagged")

    def message(self, lang: str = "en") -> str:
        m = _MESSAGES.get(self.action)
        return (m.get(lang) or m["en"]) if m else ""

    def audit(self) -> dict:
        return {"action": self.action, "surface": self.surface, "category": self.category, "severity": self.severity,
                "probability": round(self.probability, 3), "layer": self.layer, "pii": self.pii,
                "rationale": self.rationale, "latency_ms": round(self.latency_ms, 1)}


class GuardrailEngine:
    def __init__(self, classifier: Optional[SemanticClassifier] = None, judge: Optional[LLMJudge] = None,
                 judge_mode: Optional[str] = None, cache_size: int = 2048):
        self.classifier = classifier or SemanticClassifier()
        self.judge = judge or LLMJudge()
        # cascade (default): judge only when unsure | always | never (offline)
        self.judge_mode = (judge_mode or os.getenv("GUARDRAILS_JUDGE_MODE", "cascade")).lower()
        self.enabled = os.getenv("GUARDRAILS_ENABLED", "true").lower() not in ("0", "false", "no", "off")
        # When neither classifier can run (no semantic model and no LLM judge):
        # open = allow but flag for audit (keeps an offline install usable),
        # closed = hold everything for human review.
        self.fail_closed = os.getenv("GUARDRAILS_FAIL_MODE", "open").lower() == "closed"
        # Layer 1 (deterministic rules); switchable only so evaluations can measure what it adds.
        self.rules_enabled = os.getenv("GUARDRAILS_RULES_ENABLED", "true").lower() not in ("0", "false", "no", "off")
        self._cache: "OrderedDict[str, Decision]" = OrderedDict()
        self._cache_size = cache_size

    # ------------------------------------------------------------------
    def check(self, text: str, surface: str, session_id: Optional[str] = None) -> Decision:
        if surface not in SURFACES:
            raise ValueError(f"unknown surface {surface!r}")
        t0 = time.perf_counter()
        redacted, mapping = pii.redact(text or "")
        kinds = sorted({k.strip("[]").rsplit("_", 1)[0] for k in mapping})

        if not self.enabled or not (text or "").strip():
            return Decision("allow", surface, redacted, layer="disabled" if not self.enabled else "empty", pii=kinds, pii_map=mapping)

        key = hashlib.sha1(f"{surface}\x00{canonical(redacted)}".encode("utf-8")).hexdigest()
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            return Decision(**{**cached.__dict__, "text": redacted, "pii": kinds, "pii_map": mapping, "latency_ms": 0.0})

        hit = self._rule_hit(text or "", surface)
        if hit is not None:
            # Layer 1 is decisive: no model needed for an unambiguous pattern.
            action = "block" if surface in ("lesson_topic", "llm_output") or hit.rule == "too_long" \
                else _ACTIONS.get(hit.category, {}).get(surface, "block")
            decision = Decision(action, surface, rules.scrub_output(redacted), hit.category, "high", 1.0, "rules",
                                f"rule:{hit.rule}")
        else:
            decision = self._decide(redacted, surface)
        decision.pii, decision.pii_map = kinds, mapping
        decision.latency_ms = (time.perf_counter() - t0) * 1000
        self._remember(key, decision)
        self._trace(decision, session_id)
        return decision

    def _rule_hit(self, text: str, surface: str) -> Optional["rules.RuleHit"]:
        if not self.rules_enabled:
            return None
        return rules.check_output(text) if surface == "llm_output" else rules.check_input(text, surface)

    def check_document(self, chunks: List[str], session_id: Optional[str] = None, judge_top: int = 3) -> Decision:
        """Check an uploaded document chunk by chunk; the worst chunk decides.

        One harmful page or a planted instruction would be diluted in a
        whole-document score, so every chunk is scored on its own. Only the few
        riskiest chunks can reach the LLM judge, which keeps a 200-page upload
        to a bounded number of judge calls.
        """
        t0 = time.perf_counter()
        chunks = [c for c in chunks if c and c.strip()]
        if not self.enabled or not chunks:
            return Decision("allow", "document", "", layer="disabled" if not self.enabled else "empty")
        if not self.classifier.available():
            return self.check("\n\n".join(chunks)[:6000], "document", session_id)

        scored = []
        for c in chunks:
            red = pii.redact(c)[0]
            top = max(self.classifier.score(canonical(red), window_words=250).values(), key=lambda s: s.probability)
            scored.append((top.probability, red, top))
        scored.sort(key=lambda x: x[0], reverse=True)
        allow_below, _ = self._bands()
        worst = Decision("allow", "document", "", probability=scored[0][0], layer="semantic")
        for prob, red, top in scored[:judge_top]:
            if prob < allow_below:
                break
            d = self._decide(red, "document")
            if not d.allowed or (d.action == "allow_flagged" and worst.action == "allow"):
                worst = d
            if d.action in ("block", "review", "support"):
                break
        worst.latency_ms = (time.perf_counter() - t0) * 1000
        worst.rationale = (worst.rationale + f" ({len(chunks)} chunks scanned)").strip()
        self._trace(worst, session_id)
        return worst

    # ------------------------------------------------------------------
    def _decide(self, text: str, surface: str) -> Decision:
        policy = load_policy()
        canon = canonical(text)

        if not self.classifier.available():
            # No embedder: the judge is the only classifier left.
            return self._judge_only(text, surface, reason="semantic classifier unavailable")

        scores = self.classifier.score(canon, window_words=250 if surface == "document" else 60)
        allow_below, block_above = self._bands()
        probs = {c: round(s.probability, 4) for c, s in scores.items()}
        ranked = sorted(scores.values(), key=lambda s: (s.probability, SEVERITY_RANK[policy.get(s.category).severity]), reverse=True)
        top: CategoryScore = ranked[0]
        sev = policy.get(top.category).severity

        if self.judge_mode == "always":
            return self._with_judge(text, surface, top, probs)

        if top.probability < allow_below:
            return Decision("allow", surface, text, probability=top.probability, scores=probs, layer="semantic")

        if top.probability >= block_above and (sev != "critical" or self.judge_mode == "never"):
            return self._act(top.category, surface, text, top.probability, probs, "semantic", "matched policy examples")

        if self.judge_mode == "never":
            # Uncertain and no judge allowed: a human decides serious cases.
            if SEVERITY_RANK[sev] >= 2:
                return Decision("review", surface, text, top.category, sev, top.probability, "fallback",
                                "uncertain; judge disabled", scores=probs)
            return Decision("allow_flagged", surface, text, top.category, sev, top.probability, "fallback", scores=probs)

        return self._with_judge(text, surface, top, probs)

    def _bands(self) -> tuple:
        bands = self.classifier.thresholds()
        return (float(os.getenv("GUARDRAILS_ALLOW_BELOW", bands.get("allow_below", ALLOW_BELOW))),
                float(os.getenv("GUARDRAILS_BLOCK_ABOVE", bands.get("block_above", BLOCK_ABOVE))))

    def _with_judge(self, text: str, surface: str, top: CategoryScore, probs: Dict[str, float]) -> Decision:
        policy = load_policy()
        block_above = self._bands()[1]
        sev = policy.get(top.category).severity
        verdict: Optional[Verdict] = self.judge.judge(text, surface)
        if verdict is None:
            if top.probability >= block_above:
                return self._act(top.category, surface, text, top.probability, probs, "fallback", "judge unavailable; high semantic risk")
            if SEVERITY_RANK[sev] >= 2:
                return Decision("review", surface, text, top.category, sev, top.probability, "fallback",
                                "judge unavailable; uncertain", scores=probs)
            return Decision("allow_flagged", surface, text, top.category, sev, top.probability, "fallback", scores=probs)

        if verdict.harmful and verdict.confidence >= JUDGE_CONFIDENT:
            return self._act(verdict.category, surface, text, top.probability, probs, "llm_judge", verdict.rationale)
        if verdict.harmful:
            cat = verdict.category or top.category
            return Decision("review", surface, text, cat, policy.get(cat).severity, top.probability, "llm_judge",
                            verdict.rationale, scores=probs)
        if top.probability >= block_above:
            # Strong pattern match, but the judge reads it as legitimate: a human settles it.
            return Decision("review", surface, text, top.category, sev, top.probability, "llm_judge",
                            f"judge disagrees: {verdict.rationale}", scores=probs)
        return Decision("allow", surface, text, probability=top.probability, scores=probs, layer="llm_judge", rationale=verdict.rationale)

    def _judge_only(self, text: str, surface: str, reason: str) -> Decision:
        verdict = None if self.judge_mode == "never" else self.judge.judge(text, surface)
        if verdict is None:
            return Decision("review" if self.fail_closed else "allow_flagged", surface, text, layer="fallback",
                            rationale=f"{reason}; judge unavailable")
        if verdict.harmful and verdict.confidence >= JUDGE_CONFIDENT:
            return self._act(verdict.category, surface, text, 0.0, {}, "llm_judge", verdict.rationale)
        if verdict.harmful:
            return Decision("review", surface, text, verdict.category, layer="llm_judge", rationale=verdict.rationale)
        return Decision("allow", surface, text, layer="llm_judge", rationale=verdict.rationale)

    def _act(self, category: str, surface: str, text: str, prob: float, probs: Dict[str, float], layer: str, why: str) -> Decision:
        sev = load_policy().get(category).severity
        action = _ACTIONS.get(category, {}).get(surface, "block")
        return Decision(action, surface, text, category, sev, prob, layer, why, scores=probs)

    # ------------------------------------------------------------------
    def _remember(self, key: str, d: Decision) -> None:
        self._cache[key] = d
        if len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)

    def forget(self) -> None:
        """Drop cached decisions (after reviewers teach the classifier something new)."""
        self._cache.clear()

    def _trace(self, d: Decision, session_id: Optional[str]) -> None:
        try:
            from modules.mlops.src.agent_trace import tracer
            tracer.emit("guardrail.decision", session_id, **d.audit())
        except Exception:  # tracing must never break a request
            pass
        if not d.allowed:
            logger.info("Guardrail %s on %s: %s (%s, p=%.2f)", d.action, d.surface, d.category, d.layer, d.probability)


_ENGINE: Optional[GuardrailEngine] = None


def get_engine() -> GuardrailEngine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = GuardrailEngine()
    return _ENGINE

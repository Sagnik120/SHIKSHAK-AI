"""Personal-information detection and redaction.

Each recognizer proposes candidates by shape and then *validates* them, the way
Microsoft Presidio does: an Aadhaar number must pass the Verhoeff checksum, a
card number the Luhn checksum, a phone number India's numbering plan. Shape
alone would flag every long number in a maths answer.

Detected spans are replaced with typed placeholders ([EMAIL_1], [PHONE_1]) before
text is sent to an external LLM or written to logs. An optional NER model can
add names and addresses where one is installed (see `register`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class PIISpan:
    kind: str
    start: int
    end: int
    text: str
    score: float


# --- validators ----------------------------------------------------------------

_V_D = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5], [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
        [3, 4, 0, 1, 2, 8, 9, 5, 6, 7], [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
        [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3], [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
        [9, 8, 7, 6, 5, 4, 3, 2, 1, 0]]
_V_P = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4], [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
        [8, 9, 1, 6, 0, 4, 3, 5, 2, 7], [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
        [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8]]


def verhoeff_ok(digits: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _V_D[c][_V_P[i % 8][int(ch)]]
    return c == 0


def luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


# --- recognizers -------------------------------------------------------------------
# (kind, candidate pattern, validator returning a confidence or 0 to reject)

def _aadhaar(m: str) -> float:
    d = _digits(m)
    return 0.95 if len(d) == 12 and d[0] not in "01" and verhoeff_ok(d) else 0.0


def _card(m: str) -> float:
    d = _digits(m)
    return 0.95 if 13 <= len(d) <= 19 and luhn_ok(d) and len(set(d)) > 1 else 0.0


def _phone(m: str) -> float:
    d = _digits(m)
    if len(d) == 12 and d.startswith("91"):
        d = d[2:]
    elif len(d) == 11 and d.startswith("0"):
        d = d[1:]
    # Indian mobile numbers are 10 digits starting 6-9; reject runs like 9999999999.
    return 0.85 if len(d) == 10 and d[0] in "6789" and len(set(d)) > 3 else 0.0


_RECOGNIZERS: List[Tuple[str, re.Pattern, Callable[[str], float]]] = [
    ("EMAIL", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]{2,}\b"), lambda m: 0.99),
    ("AADHAAR", re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b"), _aadhaar),
    ("CARD", re.compile(r"\b(?:\d[ -]?){13,19}\b"), _card),
    ("PHONE", re.compile(r"(?<![\w.])(?:\+?91[\s-]?|0)?[6-9](?:[\s-]?\d){9}\b"), _phone),
    ("PAN", re.compile(r"\b[A-Z]{3}[ABCFGHLJPTK][A-Z]\d{4}[A-Z]\b"), lambda m: 0.9),
    ("UPI", re.compile(r"\b[\w.-]{2,}@(?:ok\w+|ybl|ibl|axl|upi|paytm|apl|icici|sbi|hdfcbank)\b", re.I), lambda m: 0.9),
    ("IFSC", re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b"), lambda m: 0.8),
    ("IP_ADDRESS", re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"), lambda m: 0.7),
]

# Optional model-based recognizers (e.g. a NER model for names/addresses).
_EXTRA: List[Callable[[str], List[PIISpan]]] = []


def register(recognizer: Callable[[str], List[PIISpan]]) -> None:
    """Add a model-based recognizer; it returns spans for the text it is given."""
    _EXTRA.append(recognizer)


# Context words near a number shift its confidence (as in Presidio): "call me on"
# makes a phone number likelier, "divided by" makes it arithmetic.
_CONTEXT = {
    "PHONE": (re.compile(r"call|phone|mobile|number|whats\s?app|contact|sms|text me|ring|फ़?ोन|नंबर|mob\.?", re.I),
              re.compile(r"solve|divid|multipl|times|sum|product|plus|minus|equals|calculate|remainder|[+*/×÷=^]", re.I)),
    "AADHAAR": (re.compile(r"aadha+r|uid|आधार", re.I), re.compile(r"solve|multipl|divid|sum|calculate|[+*/×÷=^]", re.I)),
}
_CONTEXT_CHARS = 40


def _in_context(text: str, kind: str, start: int, end: int, score: float) -> float:
    rules = _CONTEXT.get(kind)
    if not rules:
        return score
    window = text[max(0, start - _CONTEXT_CHARS):start] + " " + text[end:end + _CONTEXT_CHARS]
    boost, damp = rules
    if boost.search(window):
        return min(1.0, score + 0.1)
    if damp.search(window):
        return score - 0.45
    return score


def detect(text: str, min_score: float = 0.5) -> List[PIISpan]:
    spans: List[PIISpan] = []
    for kind, pattern, validate in _RECOGNIZERS:
        for m in pattern.finditer(text):
            score = validate(m.group(0))
            if score > 0:
                score = _in_context(text, kind, m.start(), m.end(), score)
            if score >= min_score:
                spans.append(PIISpan(kind, m.start(), m.end(), m.group(0), score))
    for rec in _EXTRA:
        try:
            spans += [s for s in rec(text) if s.score >= min_score]
        except Exception:  # a broken optional model must never break redaction
            continue
    # Keep the highest-confidence span where two overlap (a card number is not also a phone).
    spans.sort(key=lambda s: (-s.score, s.start))
    kept: List[PIISpan] = []
    for s in spans:
        if all(s.end <= k.start or s.start >= k.end for k in kept):
            kept.append(s)
    return sorted(kept, key=lambda s: s.start)


def redact(text: str, spans: Optional[List[PIISpan]] = None) -> Tuple[str, Dict[str, str]]:
    """Replace PII with typed placeholders. Returns (redacted text, placeholder -> original)."""
    spans = detect(text) if spans is None else spans
    out, mapping, counts, last = [], {}, {}, 0
    for s in spans:
        counts[s.kind] = counts.get(s.kind, 0) + 1
        tag = f"[{s.kind}_{counts[s.kind]}]"
        mapping[tag] = s.text
        out.append(text[last:s.start])
        out.append(tag)
        last = s.end
    out.append(text[last:])
    return "".join(out), mapping

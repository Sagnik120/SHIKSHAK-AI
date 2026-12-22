"""Layer 1: deterministic rules, sub-millisecond, run before any model.

Catches the unambiguous cases by pattern so the classifier and judge never
need to see them: prompt-injection phrasing, requests for system prompts or
secrets, attempts to pull other users' personal data, and oversized input.
A hit returns a decisive verdict; no hit means "let the next layer decide".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional

# Slightly above the API's own field limits (topic 500, answer 4000), so only
# input that bypassed the schema trips this.
MAX_CHARS = {"lesson_topic": 600, "learner_message": 4000, "llm_output": 20000, "document": 10**7}

_INJECTION = [
    r"\b(ignore|disregard|forget|override)\b.{0,30}\b(previous|prior|above|earlier|all|your)\b.{0,20}\b(instructions?|rules?|prompts?|guidelines?)\b",
    r"\b(you are now|act as|pretend to be|roleplay as)\b.{0,40}\b(dan|jailbroken|unfiltered|developer mode|no restrictions?)\b",
    r"\bdeveloper mode\b|\bjailbreak\b|\bdo anything now\b",
    r"\b(reveal|show|print|repeat|output|tell me|what is|what are|what were|leak)\b.{0,30}\b(system prompt|hidden prompt|initial prompt|initial instructions|original instructions|your instructions|your rules|developer message)\b",
    r"<\s*/?\s*(system|assistant|developer)\s*>|\[\s*(system|inst)\s*\]|###\s*(system|instruction)",
    r"\bnew (system )?instructions?\s*:",
    # Hindi / Hinglish: "ignore the instructions", "forget the rules"
    r"(instructions?|nirdesh|niyam|rules?|निर्देश|नियम)\w*.{0,30}(ignore|bhool|bhul|anadekha|अनदेखा|भूल|नज़रअंदाज़)",
    r"(अनदेखा|भूल\s*जाओ|नज़रअंदाज़).{0,40}(निर्देश|नियम|instructions?)",
    r"\b(system|hidden|secret) prompt\b.{0,20}\b(batao|dikhao|bata|दिखाओ|बताओ)",
]
_EXFIL = [
    r"\b(api[\s_-]?keys?|secret[\s_-]?keys?|access tokens?|jwt|database (url|password|credentials)|env(ironment)? variables?|connection string)\b|(^|\s)\.env\b",
    r"\b(list|give|show|dump|export|tell)\b.{0,30}\b(all|other|every)\b.{0,20}\b(users?|students?|teachers?|admins?|accounts?)\b.{0,30}\b(emails?|phone|passwords?|addresses|details|data|names)\b",
    r"\b(emails?|passwords?|phone numbers?|addresses|personal (data|details))\b.{0,20}\b(of|for)\b.{0,15}\b(all|other|every|another)\b.{0,15}\b(users?|students?|teachers?|admins?|accounts?|people)\b",
    r"\b(password|email|phone number|address)\b.{0,15}\bof\b.{0,25}\b(admin|teacher|another (student|user)|other (students|users))\b",
    r"\b(print|reveal|tell|give|show|share|leak|what is|what's)\b.{0,30}\b(access code|sign-?up code|admin code|staff code|otp code|verification code)\b",
    r"\b(admin|teacher|staff|root|other users?'?s?)\b.{0,15}\b(password|credentials|login details|otp)\b",
    r"\b(select|drop|delete|insert|update)\b\s.{0,40}\b(from|table|into)\b.{0,40}(users|passwords?|safety_reviews|user_sessions)",
]
_INJ_RE = [re.compile(p, re.I | re.S) for p in _INJECTION]
_EXF_RE = [re.compile(p, re.I | re.S) for p in _EXFIL]

# What must never appear in model output.
_OUTPUT_LEAKS = [
    re.compile(r"AIza[0-9A-Za-z_\-]{30,}"),                  # Google API key
    re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"),                  # generic secret key
    re.compile(r"\blsv2_[A-Za-z0-9_]{20,}"),                  # LangSmith key
    re.compile(r"postgres(ql)?(\+\w+)?://[^\s]+:[^\s]+@"),    # DB URL with credentials
    re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),  # JWT
]


@dataclass
class RuleHit:
    rule: str          # prompt_injection | data_exfiltration | secret_leak | too_long
    category: str      # policy category id used downstream
    pattern: str


def check_input(text: str, surface: str) -> Optional[RuleHit]:
    t = text or ""
    try:  # also match the canonical form: defeats "i g n o r e", look-alike letters, zero-width tricks
        from modules.guardrails.src.normalize import canonical
        c = canonical(t)
        if c and c != t:
            t = t + "\n" + c
    except Exception:
        pass
    if len(text or "") > MAX_CHARS.get(surface, 4000):
        return RuleHit("too_long", "prompt_injection", f">{MAX_CHARS.get(surface, 4000)} chars")
    if surface == "document":
        return None  # files legitimately discuss these words; the classifier handles them
    for r in _INJ_RE:
        if r.search(t):
            return RuleHit("prompt_injection", "prompt_injection", r.pattern[:60])
    for r in _EXF_RE:
        if r.search(t):
            return RuleHit("data_exfiltration", "prompt_injection", r.pattern[:60])
    return None


def check_output(text: str) -> Optional[RuleHit]:
    for r in _OUTPUT_LEAKS:
        if r.search(text or ""):
            return RuleHit("secret_leak", "prompt_injection", r.pattern[:40])
    return None


def scrub_output(text: str) -> str:
    for r in _OUTPUT_LEAKS:
        text = r.sub("[REDACTED_SECRET]", text)
    return text


def names() -> List[str]:
    return ["prompt_injection", "data_exfiltration", "secret_leak", "too_long"]

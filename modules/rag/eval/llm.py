"""The evaluation's LLM calls: JSON in, JSON out, cached on disk.

Every prompt/response pair is stored in data/llm_cache.jsonl keyed by a hash of
the prompt, so re-running an evaluation costs nothing and gives identical
labels — a benchmark whose labels drift between runs cannot compare pipelines.
"""

from __future__ import annotations

import hashlib
import json
import re
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from modules.ai_agent_orchestration.src.adapters.gemini_adapter import GeminiLLMAdapter

CACHE_PATH = Path(__file__).resolve().parent / "data" / "llm_cache.jsonl"

_lock = threading.Lock()
_cache: Optional[Dict[str, Any]] = None
_adapter: Optional[GeminiLLMAdapter] = None

# The evaluation shares the app's Gemini key, whose free tier allows 500
# requests a day. A hard per-run budget keeps most of that for learners.
BUDGET = int(os.getenv("EVAL_LLM_BUDGET", "250"))
_spent = 0


class BudgetExceeded(RuntimeError):
    pass


def _load() -> Dict[str, Any]:
    global _cache
    if _cache is None:
        _cache = {}
        if CACHE_PATH.exists():
            for line in CACHE_PATH.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    _cache[row["key"]] = row["value"]
    return _cache


def _parse(text: str) -> Any:
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fenced:
        text = fenced.group(1)
    return json.loads(text)


def ask_json(prompt: str, system: str = "", tag: str = "") -> Any:
    """Ask the model for JSON. Raises if no valid JSON comes back after a retry."""
    key = hashlib.sha256(f"{tag}\x00{system}\x00{prompt}".encode("utf-8")).hexdigest()
    with _lock:
        cache = _load()
        if key in cache:
            return cache[key]

    global _adapter, _spent
    with _lock:
        if _spent >= BUDGET:
            raise BudgetExceeded(f"evaluation LLM budget of {BUDGET} calls used (EVAL_LLM_BUDGET)")
        _spent += 1
    if _adapter is None:
        # raise_on_failure: an evaluation must never silently fall back to the
        # offline mock teacher, or the labels would be fiction.
        _adapter = GeminiLLMAdapter(raise_on_failure=True)
    messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    last: Exception | None = None
    for attempt in range(8):
        try:
            value = _parse(_adapter.complete(messages))
            break
        except (json.JSONDecodeError, ValueError) as e:
            last = e
        except RuntimeError as e:
            # Quota (429) or a transient outage: wait it out with growing back-off.
            from modules.mlops.src.rate_limit import RateLimited
            if not isinstance(e, RateLimited) and "429" not in str(e) and "503" not in str(e) and "500" not in str(e):
                raise
            last = e
            time.sleep(min(90, 10 * (attempt + 1)))
    else:
        raise RuntimeError(f"LLM did not return JSON ({last})")

    with _lock:
        _cache[key] = value
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with CACHE_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"key": key, "tag": tag, "value": value}, ensure_ascii=False) + "\n")
    return value

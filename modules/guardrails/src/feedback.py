"""Examples learned from human review decisions.

When a reviewer rejects a flagged request it becomes an unsafe example for its
category; when they approve one it becomes a safe contrast example. The
semantic classifier rebuilds its example bank on the next check, so a false
positive corrected once is not repeated. Stored as JSON lines beside the
policy; GUARDRAILS_FEEDBACK_PATH can point elsewhere (e.g. a mounted volume).
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Dict, List

_lock = threading.Lock()
_cache: Dict[str, Dict[str, List[str]]] | None = None
_version = 0


def _path() -> Path:
    default = Path(__file__).resolve().parents[1] / "policy" / "learned_examples.jsonl"
    return Path(os.getenv("GUARDRAILS_FEEDBACK_PATH", str(default)))


def _load() -> Dict[str, Dict[str, List[str]]]:
    global _cache
    if _cache is None:
        _cache = {}
        p = _path()
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    _cache.setdefault(row["category"], {"unsafe": [], "safe": []})[row["label"]].append(row["text"])
    return _cache


def examples(category: str) -> Dict[str, List[str]]:
    with _lock:
        got = _load().get(category, {"unsafe": [], "safe": []})
        return {"unsafe": list(got["unsafe"]), "safe": list(got["safe"])}


def version() -> int:
    return _version


def add(category: str, text: str, label: str) -> None:
    """Record a reviewer's decision. `label` is "unsafe" or "safe"; text must already be PII-redacted."""
    if label not in ("unsafe", "safe"):
        raise ValueError(label)
    text = " ".join(text.split())[:500]
    global _version
    with _lock:
        bucket = _load().setdefault(category, {"unsafe": [], "safe": []})
        if text in bucket[label]:
            return
        bucket[label].append(text)
        p = _path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"category": category, "label": label, "text": text}, ensure_ascii=False) + "\n")
        _version += 1

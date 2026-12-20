"""The safety policy, loaded from policy/policy.json (data, not code)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Dict, List

POLICY_PATH = Path(__file__).resolve().parents[1] / "policy" / "policy.json"

SEVERITY_RANK = {"medium": 1, "high": 2, "critical": 3}


@dataclass(frozen=True)
class Category:
    id: str
    severity: str
    definition: str
    unsafe: List[str] = field(default_factory=list)
    safe: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class Policy:
    version: int
    audience: str
    principle: str
    categories: List[Category]

    def get(self, category_id: str) -> Category:
        return self.by_id()[category_id]

    def by_id(self) -> Dict[str, Category]:
        return {c.id: c for c in self.categories}

    def describe(self) -> str:
        """The policy as the LLM judge reads it."""
        lines = [f"Audience: {self.audience}", f"Principle: {self.principle}", "Categories:"]
        lines += [f"- {c.id} ({c.severity}): {c.definition}" for c in self.categories]
        return "\n".join(lines)


@lru_cache(maxsize=1)
def load_policy(path: str = str(POLICY_PATH)) -> Policy:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    cats = [Category(c["id"], c["severity"], c["definition"], list(c.get("unsafe", [])), list(c.get("safe", [])))
            for c in raw["categories"]]
    return Policy(raw["version"], raw["audience"], raw["principle"], cats)

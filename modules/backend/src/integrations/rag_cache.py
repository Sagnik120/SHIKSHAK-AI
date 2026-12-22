"""Shared, versioned cache for hybrid-RAG retrieval results.

Key: ``shikshak:rag:{doc_id}:v{corpus_version}:{sha256(normalised query|top_k|thresholds)}``

* Shared through Redis, so a question answered on replica A is a hit on B.
* Re-ingesting a document bumps its ``corpus_version``: every old key for it
  becomes unreachable in O(1) and simply ages out by TTL (no SCAN + DEL).
* Retrieval is the expensive part of answering (embedding + BM25 + cross-
  encoder rerank), so a hit skips all of it. Staleness is bounded by the
  version bump on re-index plus the TTL.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from modules.backend.src.config import settings
from modules.backend.src.core.cache import Cache, stable_hash

logger = logging.getLogger(__name__)


class SharedRetrievalCache:
    """Drop-in for rag.service._RetrievalCache (get/put/invalidate)."""

    def __init__(self, ttl_sec: Optional[float] = None) -> None:
        self.cache = Cache("rag", ttl_sec or float(settings.cache_default_ttl_sec))

    def _key(self, doc_id: str, query: str, top_k: int, params: tuple) -> str:
        # Global epoch (invalidate everything, e.g. embedding model change)
        # + per-document corpus version (that document was re-indexed).
        version = f"{self.cache.version('all-docs')}.{self.cache.version(f'doc:{doc_id}')}"
        digest = stable_hash(f"{' '.join(query.lower().split())}|{top_k}|{params}")
        return self.cache.key(doc_id, f"v{version}", digest)

    def get(self, doc_id: str, query: str, top_k: int, params: tuple = ()) -> Any:
        data = self.cache.get(self._key(doc_id, query, top_k, params))
        if data is None:
            return None
        try:
            from modules.rag.src.models import RetrievalResult

            return RetrievalResult.model_validate(data)
        except Exception:
            logger.debug("Discarding an undecodable cached retrieval result", exc_info=True)
            return None

    def put(self, doc_id: str, query: str, top_k: int, result: Any, params: tuple = ()) -> None:
        try:
            payload = result.model_dump(mode="json")
        except Exception:
            return
        self.cache.set(self._key(doc_id, query, top_k, params), payload)

    def invalidate(self, doc_id: Optional[str] = None) -> None:
        if doc_id:
            self.cache.bump_version(f"doc:{doc_id}")
        else:
            self.cache.bump_version("all-docs")

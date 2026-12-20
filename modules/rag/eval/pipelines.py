"""Retrieval pipelines under test, assembled from the project's real components.

Each variant indexes the knowledge base with the production parser/chunker and
the production ChromaVectorStoreAdapter, then ranks with some combination of
dense search, sparse search, RRF fusion and reranking. The "production"
variants call HybridRetriever.retrieve itself — thresholds, gating and all — so
their numbers are what learners actually get.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from modules.rag.eval.corpus import CorpusDoc
from modules.rag.src.embedding.base import BaseEmbeddingAdapter
from modules.rag.src.indexing.chroma_adapter import ChromaVectorStoreAdapter
from modules.rag.src.parsing.parser import parse_document
from modules.rag.src.retrieval.lexical import query_terms, term_counts
from modules.rag.src.retrieval.reranker import BGEReranker
from modules.rag.src.retrieval.retriever import HybridRetriever
from modules.rag.src.retrieval.rrf import reciprocal_rank_fusion

EVAL_DEVICE = os.getenv("EVAL_DEVICE", "cpu")


def make_embedder(name: str) -> BaseEmbeddingAdapter:
    if name == "bge-m3":
        from modules.rag.src.embedding.bge_m3 import BGEM3EmbeddingAdapter
        return BGEM3EmbeddingAdapter(device=EVAL_DEVICE)
    if name == "e5-small":
        from modules.rag.src.embedding.e5_bm25 import E5BM25EmbeddingAdapter
        return E5BM25EmbeddingAdapter(model_name="intfloat/multilingual-e5-small", device=EVAL_DEVICE)
    if name == "lexical":
        from modules.rag.src.embedding.lexical import LexicalEmbeddingAdapter
        return LexicalEmbeddingAdapter()
    raise ValueError(f"unknown embedder {name!r}")


def make_reranker(kind: str) -> Optional[BGEReranker]:
    if kind == "none":
        return None
    r = BGEReranker(device=EVAL_DEVICE)
    if kind == "lexical":
        r.enabled = False
    return r


class Index:
    """The whole knowledge base indexed with one embedder, in a private store."""

    def __init__(self, docs: List[CorpusDoc], embedder: str, sparse: str = "tfidf", chunker: Optional[Callable] = None):
        self.embedder_name = embedder
        self.sparse = sparse
        self.adapter = make_embedder(embedder)
        self._dir = tempfile.mkdtemp(prefix=f"rag-eval-{embedder}-")
        self.store = ChromaVectorStoreAdapter(persist_dir=self._dir, namespace=f"eval_{embedder.replace('-', '_')}_{sparse}")
        self.store.sparse_scoring = sparse
        self.text: Dict[str, str] = {}
        for d in docs:
            parsed = parse_document(file_bytes=d.text.encode("utf-8"), filename=d.filename,
                                    mime_type="text/plain", document_id=d.document_id)
            chunks = chunker(parsed.chunks) if chunker else parsed.chunks
            dense, sparse_w = self.adapter.embed_passages([c.text for c in chunks])
            if sparse == "bm25":
                sparse_w = [term_counts(c.text) for c in chunks]
            self.store.upsert(document_id=d.document_id, chunks=chunks, dense_embeddings=dense, sparse_weights=sparse_w)
            self.text.update({c.chunk_id: c.text for c in chunks})

    def close(self) -> None:
        shutil.rmtree(self._dir, ignore_errors=True)


@dataclass
class Variant:
    name: str
    embedder: str
    mode: str = "hybrid"            # dense | sparse | hybrid
    sparse: str = "tfidf"           # tfidf (original adapter weights) | bm25 (shared analyser + BM25)
    rerank: str = "none"            # none | lexical | cross
    pool: int = 10                  # candidates handed to the reranker
    production: bool = False        # run HybridRetriever.retrieve end to end (top 5, gated)
    rewrite: Optional[Callable[[str], List[str]]] = None   # query -> extra queries (multi-query)
    notes: str = ""
    _reranker: Optional[BGEReranker] = field(default=None, repr=False)

    def reranker(self) -> Optional[BGEReranker]:
        if self._reranker is None and self.rerank != "none":
            self._reranker = make_reranker(self.rerank)
        return self._reranker


@dataclass
class Retrieval:
    chunk_ids: List[str]
    sufficient: bool
    latency_ms: float


def _candidates(index: Index, doc_id: str, query: str, mode: str, n: int) -> List[dict]:
    dense_q, sparse_q = index.adapter.embed_query(query)
    if index.sparse == "bm25":
        sparse_q = query_terms(query)
    dense = index.store.query_dense(doc_id, dense_q, top_k=20) if mode in ("dense", "hybrid") else []
    sparse = index.store.query_sparse(doc_id, sparse_q, top_k=20) if mode in ("sparse", "hybrid") else []
    if mode == "dense":
        return dense[:n]
    if mode == "sparse":
        return sparse[:n]
    return reciprocal_rank_fusion([dense, sparse], k=60, top_n=n)


def run(variant: Variant, index: Index, doc_id: str, query: str) -> Retrieval:
    t0 = time.perf_counter()
    if variant.production:
        retriever = HybridRetriever(vector_store=index.store, embedding_adapter=index.adapter,
                                    reranker=variant.reranker() or make_reranker("lexical"))
        q = query
        if variant.rewrite:
            rewritten = variant.rewrite(query)
            q = rewritten[0] if rewritten else query
        res = retriever.retrieve(document_id=doc_id, query_text=q, top_k=5)
        return Retrieval([c.chunk_id for c in res.chunks], res.has_sufficient_context, (time.perf_counter() - t0) * 1000)

    queries = [query] + (variant.rewrite(query) if variant.rewrite else [])
    lists = [_candidates(index, doc_id, q, variant.mode, max(variant.pool, 10)) for q in queries]
    cands = lists[0] if len(lists) == 1 else reciprocal_rank_fusion(lists, k=60, top_n=max(variant.pool, 10))
    rr = variant.reranker()
    if rr is not None:
        head = rr.rerank(query=query, candidates=cands[: variant.pool], top_k=variant.pool)
        seen = {c["chunk_id"] for c in head}
        cands = head + [c for c in cands if c["chunk_id"] not in seen]
    return Retrieval([c["chunk_id"] for c in cands[:10]], True, (time.perf_counter() - t0) * 1000)


def run_all(variant: Variant, index: Index, items: List[Tuple[str, str]]) -> List[Retrieval]:
    return [run(variant, index, doc_id, q) for doc_id, q in items]

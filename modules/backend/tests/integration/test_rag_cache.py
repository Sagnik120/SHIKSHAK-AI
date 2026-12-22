"""Shared, versioned retrieval cache wired into the real RAGService."""
import pytest

from modules.backend.src.integrations.rag_cache import SharedRetrievalCache
from modules.rag.src.models import RetrievalResult


class StubRetriever:
    def __init__(self):
        self.calls = 0

    def retrieve(self, document_id, query_text, top_k, relevance_threshold, confidence_threshold):
        self.calls += 1
        return RetrievalResult(document_id=document_id, query_text=query_text, chunks=[],
                               has_sufficient_context=False, risk_level="low")


@pytest.fixture
def rag():
    from modules.rag.src.service import RAGService

    service = RAGService(vector_store=object(), embedding_adapter=object())
    service.retriever = StubRetriever()
    service._guard_degraded_embeddings = lambda result: result
    service.set_retrieval_cache(SharedRetrievalCache())
    return service


def test_repeat_questions_skip_retrieval(rag):
    for _ in range(5):
        rag.retrieve_context("doc-1", "What is attention?")
    rag.retrieve_context("doc-1", "  what is ATTENTION?  ")  # normalised: same key
    assert rag.retriever.calls == 1


def test_thresholds_are_part_of_the_key(rag):
    rag.retrieve_context("doc-1", "q", relevance_threshold=0.5)
    rag.retrieve_context("doc-1", "q", relevance_threshold=0.7)
    assert rag.retriever.calls == 2


def test_reindexing_a_document_invalidates_only_that_document(rag):
    rag.retrieve_context("doc-1", "q")
    rag.retrieve_context("doc-2", "q")
    rag._retrieval_cache.invalidate("doc-1")  # what ingest_document does
    rag.retrieve_context("doc-1", "q")
    rag.retrieve_context("doc-2", "q")
    assert rag.retriever.calls == 3  # doc-1 recomputed, doc-2 still cached


def test_global_invalidation_bumps_the_epoch(rag):
    rag.retrieve_context("doc-1", "q")
    rag._retrieval_cache.invalidate(None)
    rag.retrieve_context("doc-1", "q")
    assert rag.retriever.calls == 2


def test_cache_is_shared_across_replicas_via_redis(fake_redis):
    a, b = SharedRetrievalCache(), SharedRetrievalCache()
    result = RetrievalResult(document_id="d", query_text="q", chunks=[])
    a.put("d", "q", 4, result, (0.5, 0.52))
    hit = b.get("d", "q", 4, (0.5, 0.52))
    assert hit == result
    assert b.get("d", "q", 4, (0.6, 0.52)) is None
    keys = [k.decode() for k in fake_redis.keys("shikshak:rag:d:*")]
    assert keys and all(":v0.0:" in k for k in keys)  # versioned key layout


def test_hit_rate_is_exported_as_metrics(rag, client):
    rag.retrieve_context("doc-m", "metrics question")
    rag.retrieve_context("doc-m", "metrics question")
    text = client.get("/metrics").text
    assert 'cache_hits_total{cache="rag"}' in text and 'cache_misses_total{cache="rag"}' in text

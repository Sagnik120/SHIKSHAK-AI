"""The evaluation's metric maths, and the BM25 sparse path, on hand-checked cases."""

import math

import pytest

from modules.rag.eval.metrics import Ranked, dcg, summarize
from modules.rag.src.indexing.chroma_adapter import ChromaVectorStoreAdapter
from modules.rag.src.models import Chunk
from modules.rag.src.retrieval.lexical import analyze, query_terms, term_counts


def ranked(grades, relevant, answerable=True, sufficient=True):
    return Ranked("q", "factoid", answerable, grades, relevant, sufficient)


def test_recall_precision_hit_at_k():
    r = ranked([0, 2, 0, 1, 0], [2, 1, 1])        # 3 relevant known, 2 found in top 5
    assert r.recall(5) == pytest.approx(2 / 3)
    assert r.recall(1) == 0.0
    assert r.precision(5) == pytest.approx(2 / 5)
    assert (r.hit(1), r.hit(2)) == (0.0, 1.0)


def test_mrr_uses_first_relevant_rank():
    assert ranked([0, 0, 1], [1]).rr() == pytest.approx(1 / 3)
    assert ranked([0, 0, 0], [1]).rr() == 0.0


def test_ndcg_is_graded_and_normalised():
    # Ideal order [2, 1]: DCG = 3/log2(2) + 1/log2(3)
    ideal = 3 + 1 / math.log2(3)
    assert dcg([2, 1]) == pytest.approx(ideal)
    assert ranked([2, 1], [2, 1]).ndcg(5) == pytest.approx(1.0)
    swapped = ranked([1, 2], [2, 1]).ndcg(5)
    assert swapped == pytest.approx((1 + 3 / math.log2(3)) / ideal)
    assert swapped < 1.0


def test_summary_separates_ranking_from_rejection():
    rows = [ranked([2], [2]), ranked([0], [2], sufficient=False),          # answerable
            ranked([], [], answerable=False, sufficient=False),            # correctly declined
            ranked([], [], answerable=False, sufficient=True)]             # wrongly answered
    s = summarize(rows, ks=(1,))
    assert s["n_ranked"] == 2
    assert s["recall@1"][0] == pytest.approx(0.5)
    assert s["oos_rejection_rate"][0] == pytest.approx(0.5)
    assert s["false_rejection_rate"][0] == pytest.approx(0.5)


def test_analyzer_normalises_punctuation_case_and_suffixes():
    assert analyze("Newton's LAWS, forces and air.") == ["newton", "law", "forc", "air"]
    assert analyze("in 1947") == ["1947"]
    assert term_counts("force force law") == {"forc": 2.0, "law": 1.0}
    assert query_terms("force force") == {"forc": 1.0}


def test_bm25_prefers_the_focused_chunk(monkeypatch):
    monkeypatch.setenv("RAG_SPARSE", "bm25")
    store = ChromaVectorStoreAdapter(persist_dir=":memory:", namespace="t_bm25")
    texts = {
        "c1": "Inertia is the tendency of an object to resist changes in its motion.",
        "c2": " ".join(["Motion"] * 3 + ["is described by speed, velocity, acceleration, displacement and time"] * 6),
        "c3": "Photosynthesis converts light energy into chemical energy.",
    }
    chunks = [Chunk(chunk_id=k, document_id="d", text=v, token_count=len(v.split()), section_title=None, page_or_slide=None) for k, v in texts.items()]
    store.upsert("d", chunks, [[1.0, 0.0]] * 3, [term_counts(v) for v in texts.values()])
    top = store.query_sparse("d", query_terms("what is inertia and motion"), top_k=3)
    assert top[0]["chunk_id"] == "c1"            # matches both terms, and is short
    assert "c3" not in {r["chunk_id"] for r in top}

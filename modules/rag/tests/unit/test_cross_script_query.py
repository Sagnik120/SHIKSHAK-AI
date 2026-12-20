"""Devanagari questions against English notes are translated before retrieval;
Hindi notes, English questions and translation failures keep the original."""

import pytest

from modules.rag.src.indexing.chroma_adapter import ChromaVectorStoreAdapter
from modules.rag.src.models import Chunk
from modules.rag.src.service import RAGService


class FakeLLM:
    calls = 0

    def __init__(self, raise_on_failure=True):
        pass

    def complete(self, messages):
        FakeLLM.calls += 1
        return '{"query": "what is photosynthesis"}'


@pytest.fixture
def svc(monkeypatch):
    monkeypatch.setenv("RAG_TRANSLATE_QUERIES", "auto")
    monkeypatch.setattr("modules.ai_agent_orchestration.src.adapters.gemini_adapter.GeminiLLMAdapter", FakeLLM)
    RAGService._translations.clear()
    FakeLLM.calls = 0
    store = ChromaVectorStoreAdapter(persist_dir=":memory:", namespace="t_xscript")
    for doc, text in [("en", "Photosynthesis converts light into chemical energy."), ("hi", "प्रकाश संश्लेषण पौधों में होता है।")]:
        store._chunk_lookup[doc] = {"c": Chunk(chunk_id=f"c_{doc}", document_id=doc, text=text, token_count=5)}
    s = RAGService.__new__(RAGService)
    s.vector_store = store
    return s


def test_hindi_question_on_english_notes_is_translated_once(svc):
    assert svc._cross_script_query("en", "प्रकाश संश्लेषण क्या है?") == "what is photosynthesis"
    svc._cross_script_query("en", "प्रकाश संश्लेषण क्या है?")
    assert FakeLLM.calls == 1   # cached


def test_hindi_notes_and_english_questions_are_left_alone(svc):
    assert svc._cross_script_query("hi", "प्रकाश संश्लेषण क्या है?") == "प्रकाश संश्लेषण क्या है?"
    assert svc._cross_script_query("en", "what is photosynthesis?") == "what is photosynthesis?"
    assert FakeLLM.calls == 0


def test_translation_failure_keeps_the_question(svc, monkeypatch):
    class Down(FakeLLM):
        def complete(self, messages):
            raise RuntimeError("429")
    monkeypatch.setattr("modules.ai_agent_orchestration.src.adapters.gemini_adapter.GeminiLLMAdapter", Down)
    assert svc._cross_script_query("en", "गुरुत्वाकर्षण क्या है?") == "गुरुत्वाकर्षण क्या है?"


def test_can_be_switched_off(svc, monkeypatch):
    monkeypatch.setenv("RAG_TRANSLATE_QUERIES", "off")
    assert svc._cross_script_query("en", "प्रकाश संश्लेषण क्या है?") == "प्रकाश संश्लेषण क्या है?"

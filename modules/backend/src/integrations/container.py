"""Builds the single wired-up set of AI services the application uses."""
import logging
from typing import Any, Optional

from modules.backend.src.config import settings
from modules.ai_agent_orchestration.src.adapters.gemini_adapter import get_llm_adapter
from modules.ai_agent_orchestration.src.agents.adaptation_controller import AdaptationController
from modules.ai_agent_orchestration.src.agents.assessment import AssessmentAgent
from modules.ai_agent_orchestration.src.agents.explainer import ExplainerAgent
from modules.ai_agent_orchestration.src.agents.planner import PlannerAgent
from modules.ai_agent_orchestration.src.agents.questioner import QuestionerAgent
from modules.ai_agent_orchestration.src.service import AIOperationService
from modules.ai_agent_orchestration.src.state_machine.langgraph_adapter import (
    build_orchestration_runtime,
)
from modules.ai_agent_orchestration.src.state_machine.orchestrator import TeacherOrchestrator
from modules.avatar_voice.src.service import AvatarVoiceService
from modules.ml_core.src.service import MLCoreService
from modules.rag.src.service import RAGService

logger = logging.getLogger(__name__)

# How much of the source document the planner is shown. Enough to see what the
# document is about, small enough to stay well inside the prompt budget.
OUTLINE_CHAPTERS = 12
OUTLINE_KEY_TERMS = 24
OUTLINE_EXCERPTS = 4
OUTLINE_EXCERPT_CHARS = 700


class RAGClient:
    """Adapts RAGService to the narrow interface the orchestrator expects."""

    def __init__(self, rag_service: RAGService):
        self.rag = rag_service
        # Outlines are derived from an immutable ingested document, so caching
        # avoids re-querying the vector store on every re-plan.
        self._outlines: dict[str, dict] = {}

    def retrieve_context(self, document_id: str, concept: str) -> list[str]:
        result = self.rag.retrieve_context(document_id=document_id, query_text=concept)
        return [chunk.text for chunk in result.chunks]

    def retrieve_detailed(
        self,
        document_id: str,
        concept: str,
        topic: Optional[str] = None,
        session_id: Optional[str] = None,
        node_id: Optional[str] = None,
    ) -> dict:
        """Retrieval with its provenance kept.

        retrieve_context() throws away chunk_id, page and section, so the
        classroom could only ever show a bare excerpt with no source. Uses the
        bounded agentic loop: a weakly-grounded first pass is refined once
        before falling back to that first pass.
        """
        # AGENTIC_RAG_ENABLED=false restores exact single-pass behaviour
        # (max_refinements=0 short-circuits the loop before any retry).
        result = self.rag.retrieve_context_agentic(
            document_id=document_id,
            query_text=concept,
            topic=topic,
            session_id=session_id,
            node_id=node_id,
            max_refinements=(
                settings.agentic_rag_max_refinements if settings.agentic_rag_enabled else 0
            ),
        )
        chunks = [
            {
                "chunk_id": c.chunk_id,
                "text": c.text,
                "section_title": c.section_title,
                "page_or_slide": c.page_or_slide,
                "score": round(float(c.score), 4),
            }
            for c in result.chunks
        ]
        logger.info(
            "RAG retrieval document=%s concept=%r chunks=%s risk=%s attempts=%s refined=%r top_scores=%s ids=%s",
            document_id, concept, len(chunks), result.risk_level, result.attempts,
            result.refined_query,
            [c["score"] for c in chunks[:3]], [c["chunk_id"] for c in chunks[:5]],
        )
        return {
            "chunks": chunks,
            "risk_level": result.risk_level,
            "has_sufficient_context": result.has_sufficient_context,
            "attempts": result.attempts,
            "refined_query": result.refined_query,
        }

    def get_document_outline(self, document_id: str) -> Optional[dict]:
        """What the document is about, for planning a lesson from it.

        The planner previously received only the learner's constraints, so a
        document-sourced lesson was planned on an invented topic.
        """
        if document_id in self._outlines:
            return self._outlines[document_id]

        outline = self._build_outline(document_id)
        if outline:
            self._outlines[document_id] = outline
        return outline

    def _build_outline(self, document_id: str) -> Optional[dict]:
        chapters: list[str] = []
        key_terms: list[str] = []

        store = getattr(self.rag, "vector_store", None)
        metadata = None
        if store is not None and hasattr(store, "get_document_metadata"):
            try:
                metadata = store.get_document_metadata(document_id)
            except Exception:
                metadata = None
        if isinstance(metadata, dict):
            chapters = list(metadata.get("chapters") or [])[:OUTLINE_CHAPTERS]
            key_terms = list(metadata.get("key_terms") or [])[:OUTLINE_KEY_TERMS]

        # Pull representative passages so the planner sees the document's actual
        # subject matter, not just its headings.
        excerpts: list[str] = []
        seen: set[str] = set()
        queries = chapters[:OUTLINE_EXCERPTS] or ["overview introduction summary main topic"]
        for query in queries:
            try:
                result = self.rag.retrieve_context(
                    document_id=document_id, query_text=query, top_k=2
                )
            except Exception as exc:
                logger.warning("Outline retrieval failed for %s: %s", document_id, exc)
                continue

            for chunk in result.chunks:
                text = (chunk.text or "").strip()
                if not text or text[:80] in seen:
                    continue
                seen.add(text[:80])
                excerpts.append(text[:OUTLINE_EXCERPT_CHARS])
                if chunk.section_title and chunk.section_title not in chapters:
                    chapters.append(chunk.section_title)
                if len(excerpts) >= OUTLINE_EXCERPTS:
                    break
            if len(excerpts) >= OUTLINE_EXCERPTS:
                break

        if not excerpts and not chapters and not key_terms:
            logger.warning("Could not build an outline for document %s", document_id)
            return None

        return {
            "document_id": document_id,
            "chapters": chapters[:OUTLINE_CHAPTERS],
            "key_terms": key_terms,
            "excerpts": excerpts,
        }


def _register_safety_hooks() -> None:
    """Every agent call: redact personal information before the prompt leaves the
    server, and check generated content before a learner sees it."""
    from modules.ai_agent_orchestration.src.agents.base import set_safety_hooks
    from modules.guardrails.src import pii
    from modules.guardrails.src.engine import get_engine

    engine = get_engine()
    if not engine.enabled:
        logger.info("Guardrails disabled (GUARDRAILS_ENABLED=false)")
        return

    def output_guard(text: str):
        decision = engine.check(text, "llm_output")
        return None if decision.allowed else f"{decision.action}:{decision.category}"

    set_safety_hooks(input_redactor=lambda text: pii.redact(text)[0], output_guard=output_guard)


def get_services() -> dict[str, Any]:
    llm_adapter = get_llm_adapter()
    _register_safety_hooks()

    ml_core_service = MLCoreService(llm_adapter=llm_adapter)
    avatar_voice_service = AvatarVoiceService()
    if settings.render_queue_mode == "durable":
        # Same interface, but renders become DB-backed jobs with retries,
        # leases, a dead-letter queue and progress events (workers/render_queue.py).
        from modules.backend.src.workers.render_queue import DurableAvatarFacade

        avatar_voice_service = DurableAvatarFacade(avatar_voice_service)
    rag_service = RAGService()
    from modules.backend.src.integrations.rag_cache import SharedRetrievalCache

    rag_service.set_retrieval_cache(SharedRetrievalCache())

    orchestrator = TeacherOrchestrator(
        planner=PlannerAgent(llm_adapter=llm_adapter),
        explainer=ExplainerAgent(llm_adapter=llm_adapter),
        questioner=QuestionerAgent(llm_adapter=llm_adapter),
        controller=AdaptationController(),
        assessor=AssessmentAgent(llm_adapter=llm_adapter),
        rag_client=RAGClient(rag_service),
        ml_core_client=ml_core_service,
        avatar_client=avatar_voice_service,
    )

    # ORCHESTRATION_RUNTIME=langgraph executes the same graph through LangGraph.
    # Defaults to the built-in dispatcher, and falls back to it if the optional
    # dependency is missing, so the teaching loop can never fail to start.
    orchestrator = build_orchestration_runtime(orchestrator, settings.orchestration_runtime)

    return {
        "ai_service": AIOperationService(orchestrator=orchestrator),
        "ml_core_service": ml_core_service,
        "avatar_voice_service": avatar_voice_service,
        "rag_service": rag_service,
    }


services = get_services()

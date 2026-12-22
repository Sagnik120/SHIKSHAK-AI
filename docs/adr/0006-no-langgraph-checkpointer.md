# ADR-0006: No LangGraph checkpointer

**Context.** The teaching FSM can run through LangGraph
(`langgraph_adapter.py`). LangGraph offers `PostgresSaver` checkpointing.

**Decision.** Not adopted. The classroom executes **one node per call**: it
renders video and waits for the learner between steps. Durable state
(current FSM state, mastery, interactions, events) is already committed to
Postgres on every transition by the lesson service. A checkpointer would
store a second, redundant copy of graph state that the app never resumes from,
and the live session objects (agents' models) are deliberately kept out of
graph state because they are not serialisable.

**Revisit if** the graph runs multi-node autonomously (for example, an agentic
planner loop) where resuming mid-graph after a crash matters.

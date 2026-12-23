"""interpret -> confirm -> generate -> guard -> execute, with a bounded repair edge."""
from __future__ import annotations

import uuid
from pathlib import Path

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from src.config import LLMClient
from src.nodes import VARIANTS, Nodes, Variant
from src.state import AgentState, CallerType


def build_graph(
    llm: LLMClient,
    variant: Variant = VARIANTS["gate"],
    db_path: Path | None = None,
    semantic_path: Path | None = None,
):
    n = Nodes(llm, variant, db_path, semantic_path)
    g = StateGraph(AgentState)
    for name in ("interpret", "confirm", "generate", "guard", "execute"):
        g.add_node(name, getattr(n, name))
    g.add_edge(START, "interpret")
    g.add_edge("interpret", "confirm")
    g.add_conditional_edges(
        "confirm",
        lambda s: END if s.get("status") in ("clarification_required", "cancelled") else "generate",
        ["generate", END])
    g.add_edge("generate", "guard")

    def after_guard(s: AgentState):
        if not s["error"]:
            return "execute"
        return END if s.get("status") == "failed" else "generate"

    g.add_conditional_edges("guard", after_guard, ["execute", "generate", END])
    g.add_conditional_edges(
        "execute", lambda s: END if s.get("status") in ("ok", "failed") else "generate",
        ["generate", END])
    graph = g.compile(checkpointer=MemorySaver())
    graph.system_prompt = n.system  # hashed into eval reports
    return graph


def _config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


def _result(out: dict, thread_id: str) -> dict:
    if out.get("__interrupt__"):
        return {"status": "awaiting_confirmation", "thread_id": thread_id,
                "spec": out["__interrupt__"][0].value, "trace": _trace(out)}
    result = {"status": out["status"], "thread_id": thread_id, "trace": _trace(out)}
    if out["status"] == "ok":
        result |= {k: out[k] for k in ("sql", "explanation", "columns", "rows", "truncated", "warnings")}
    elif out["status"] == "failed":
        result |= {"sql": out["sql"], "error": out["error"]}
    elif out["status"] == "clarification_required":
        result |= {"clarification": out["clarification"]}
    return result


def _trace(out: dict) -> dict:
    keys = ("retries", "attempts", "gate_source", "gate_reasons", "llm_calls",
            "prompt_tokens", "completion_tokens", "llm_latency_s")
    return {k: out.get(k) for k in keys}


def ask(graph, question: str, caller_type: CallerType, thread_id: str | None = None) -> dict:
    if caller_type not in ("human", "llm"):
        raise ValueError("caller_type must be 'human' or 'llm'")
    thread_id = thread_id or uuid.uuid4().hex
    state: AgentState = {  # every field reset, so a reused thread carries nothing over
        "question": question, "caller_type": caller_type, "resolved_query": question,
        "interpretation": None, "gate_reasons": [], "gate_source": None, "sql": None,
        "error": None, "repairable": False, "retries": 0, "attempts": [], "status": "",
        "columns": [], "rows": [], "truncated": False, "warnings": [], "explanation": "",
        "clarification": None, "llm_calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
        "llm_latency_s": 0.0,
    }
    return _result(graph.invoke(state, _config(thread_id)), thread_id)


def resume(graph, thread_id: str, reply: dict) -> dict:
    """reply: {"action": "approve"} | {"action": "choose", "choice": ...}
    | {"action": "edit", "text": ...}. Anything else cancels."""
    if not graph.get_state(_config(thread_id)).next:
        raise ValueError(f"Thread {thread_id} is not waiting for confirmation")
    return _result(graph.invoke(Command(resume=reply), _config(thread_id)), thread_id)

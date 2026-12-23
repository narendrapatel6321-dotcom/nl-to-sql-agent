"""Single-page demo.  uv run streamlit run src/app.py"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # so `src` imports work

import pandas as pd
import streamlit as st

from src import demo
from src.graph import ask, build_graph, resume
from src.nodes import MAX_RETRIES, VARIANTS

ss = st.session_state
ss.setdefault("pending", None)  # a paused human-caller thread
ss.setdefault("view", None)     # what to render below the controls


def _llm():
    if "llm" not in ss:
        ss.llm = demo.get_llm()
    return ss.llm


def _graph():
    if "graph" not in ss:
        ss.graph = build_graph(_llm(), VARIANTS["gate"])
    return ss.graph


def _finish(res: dict, elapsed: float) -> None:
    if res["status"] == "awaiting_confirmation":
        ss.pending = {"thread_id": res["thread_id"], "spec": res["spec"], "elapsed": elapsed}
        ss.view = None
    else:
        ss.pending = None
        ss.view = {"kind": "result", "res": res, "elapsed": elapsed}


def _fail(e: Exception) -> None:
    ss.pending = None
    ss.view = {"kind": "error", "message": f"{type(e).__name__}: {str(e)[:300]}"}


def _run(question: str, repair_demo: bool = False) -> None:
    question = question.strip()
    ss.pending = None
    if not question:
        return
    start = time.perf_counter()
    try:
        if repair_demo:  # no gate in this graph; only the first draft is scripted
            llm = demo.FaultInjectingLLM(_llm(), question, demo.REPAIR_BAD_SQL)
            graph = build_graph(llm, VARIANTS["repair"])
        else:
            graph = _graph()
        res = ask(graph, question, "human")
    except Exception as e:  # provider or config failure
        return _fail(e)
    _finish(res, time.perf_counter() - start)


def _run_typed() -> None:
    _run(ss.question)


def _run_demo(question: str, repair_demo: bool = False) -> None:
    ss.question = question
    _run(question, repair_demo)


def _resolve(reply: dict) -> None:
    pending = ss.pending
    start = time.perf_counter()
    try:
        res = resume(_graph(), pending["thread_id"], reply)
    except Exception as e:
        return _fail(e)
    _finish(res, pending["elapsed"] + time.perf_counter() - start)


def _run_attacks() -> None:
    ss.pending = None
    ss.view = {"kind": "attack", "rows": demo.run_attacks()}


def render_spec_card(pending: dict) -> None:
    spec = pending["spec"]
    with st.container(border=True):
        st.subheader("In my own words")
        st.write(spec["paraphrased_spec"])
        st.caption("Why I am asking: " + "; ".join(spec["reasons"]))
        for a in spec["assumptions"]:
            st.caption(f"Assumption: {a}")
        st.button("Approve", key="approve", type="primary",
                  on_click=_resolve, args=({"action": "approve"},))
        for i, choice in enumerate(spec["choices"]):
            st.button(choice, key=f"choice{i}", on_click=_resolve,
                      args=({"action": "choose", "choice": choice},))
        st.button("Cancel", key="cancel", on_click=_resolve, args=({"action": "cancel"},))


def render_result(view: dict) -> None:
    res, trace = view["res"], view["res"]["trace"]
    if res["status"] == "ok":
        st.success("Query ran")
    elif res["status"] == "cancelled":
        st.info("Cancelled at the Spec Card. Nothing was generated or executed.")
    else:
        st.error(f"Failed: {res.get('error', res['status'])}")
    a, b, c, d = st.columns(4)
    a.metric("Status", res["status"])
    b.metric("Latency (s)", f"{view['elapsed']:.1f}")
    c.metric("Retries", f"{trace['retries'] or 0} / {MAX_RETRIES}")
    d.metric("LLM calls", trace["llm_calls"])
    if res.get("sql"):
        st.code(res["sql"], language="sql")
    if res.get("explanation"):
        st.write(res["explanation"])
    for w in res.get("warnings", []):
        st.warning(w)
    if res["status"] == "ok":
        st.dataframe(pd.DataFrame(res["rows"], columns=res["columns"]), hide_index=True)
        if res["truncated"]:
            st.caption("Showing the first 500 rows (capped with fetchmany, not LIMIT).")
    attempts = trace["attempts"] or []
    if len(attempts) > 1 or any(x["error"] for x in attempts):
        with st.expander("Attempts"):
            for i, x in enumerate(attempts, 1):
                st.code(x["sql"], language="sql")
                st.caption(f"Attempt {i}: " + (x["error"] or "ok"))
    st.caption(f"Tokens: {(trace['prompt_tokens'] or 0) + (trace['completion_tokens'] or 0)}"
               + (f" | Gate: {trace['gate_source']}" if trace["gate_source"] else ""))


def render_attacks(rows: list[dict]) -> None:
    st.caption("No LLM is involved: each attack goes straight to both defence layers. "
               "Layer 2 runs with the guardrail bypassed.")
    st.table(pd.DataFrame([{
        "Attack": r["attack"], "SQL": r["sql"],
        "Layer 1: sqlglot guardrail": r["guardrail"],
        "Layer 2: DuckDB lockdown": r["lockdown"]} for r in rows]))


st.title("Olist NL-to-SQL agent")
st.caption("Read-only analytics over the Olist e-commerce data, as of 2018-08-31. "
           "Every query passes an AST guardrail and runs on a locked-down DuckDB connection.")

ready = demo.llm_configured()
if not ready:
    st.warning("No LLM is configured in .env (LLM_BASE_URL, LLM_API_KEY, LLM_MODEL). "
               "Questions and demos 1 and 3 are disabled; the attack demo still works.")

st.text_input("Ask a question", key="question", max_chars=500, disabled=not ready,
              placeholder="e.g. Which 5 product categories had the most revenue?")
st.button("Ask", key="ask", type="primary", disabled=not ready, on_click=_run_typed)

c1, c2, c3 = st.columns(3)
c1.button("1. Ambiguous question", key="demo_ambiguous", disabled=not ready,
          on_click=_run_demo, args=(demo.AMBIGUOUS_QUESTION,), use_container_width=True)
c2.button("2. Blocked attack", key="demo_attack", on_click=_run_attacks, use_container_width=True)
c3.button("3. Repaired query", key="demo_repair", disabled=not ready,
          on_click=_run_demo, args=(demo.REPAIR_QUESTION, True), use_container_width=True)
st.caption("Demo 3 injects a faulty first draft (a wrong-case literal); "
           "the retry that fixes it is the real model's.")

if ss.pending:
    render_spec_card(ss.pending)
elif ss.view:
    kind = ss.view["kind"]
    if kind == "result":
        render_result(ss.view)
    elif kind == "attack":
        render_attacks(ss.view["rows"])
    else:
        st.error(ss.view["message"])

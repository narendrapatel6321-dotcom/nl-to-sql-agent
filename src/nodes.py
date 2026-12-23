"""Graph nodes and the deterministic helpers they use."""
from __future__ import annotations

import datetime as dt
import json
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from langgraph.types import interrupt
from pydantic import ValidationError
from sqlglot import exp

from src.config import LLMClient
from src.db import connect_readonly
from src.guardrail import ALLOWED_TABLES, GuardrailError, execute_validated, validate
from src.prompts import extract_sql, schema_text, system_prompt
from src.state import AgentState, ClarificationRequired, IntentInterpretation

MAX_RETRIES = 3
MIN_CONFIDENCE = 0.5  # self-reported and uncalibrated, so only a weak backstop


@dataclass(frozen=True)
class Variant:
    semantic: bool = False
    repair: bool = False
    gate: bool = False


VARIANTS = {  # cumulative: each adds one component to the previous
    "baseline": Variant(),
    "semantic": Variant(semantic=True),
    "repair": Variant(semantic=True, repair=True),
    "gate": Variant(semantic=True, repair=True, gate=True),
}


# ---------------------------------------------------------------- intent rules
# Only for wording the semantic layer does NOT settle. "revenue" and "customers"
# are defined there, so they never trigger.
RULES: list[tuple[str, str, str | None, list[str]]] = [
    ("money basis is unclear",
     r"\b(sales|order value|gmv|spend|spent|turnover)\b",
     r"\b(revenue|price|freight|payments?|paid)\b",
     ["Item price only (the revenue definition)", "Item price plus freight", "Amount paid (payment_value)"]),
    ("time window is vague",
     r"\b(recent|recently|lately)\b",
     None,
     ["Last month (August 2018)", "Last 90 days up to 2018-08-31"]),
    ("customer could mean person or per-order record",
     r"\bcustomer (accounts?|ids?)\b",
     r"\bunique\b",
     ["Unique people (customer_unique_id)", "Per-order records (customer_id)"]),
]


def rule_hits(question: str) -> list[tuple[str, list[str]]]:
    q = question.lower()
    return [(reason, choices) for reason, trigger, unless, choices in RULES
            if re.search(trigger, q) and not (unless and re.search(unless, q))]


GATE_PROMPT = """You check whether a data question can be answered without asking the user.
A term explicitly settled by the business definitions below is NOT ambiguous.
Otherwise, set needs_confirmation to true whenever a careful analyst would ask one quick
clarifying question before writing SQL because two reasonable readings would give
materially different results. Check specifically for:
- Metric or column collision: a term could map to more than one column or formula
  (e.g., item price vs. payment value, row count vs. distinct orders/customers).
- Ranking or vague threshold: words like "best", "top", "worst", "popular", "high-value",
  or "underperforming" without an explicit metric, tie-breaker, or minimum sample size.
- Inclusion / status scope: whether canceled, refunded, pending, or uncategorized rows
  belong in the result when the question does not say.
- Time window or date column: vague windows like "recent", "latest", or "trend", or
  multiple timestamp columns when the question does not specify which one.

Do NOT silently pick a default for any of the above—set needs_confirmation to true and
state your proposed default inside paraphrased_spec and assumptions_made.
Set needs_confirmation to false only when the metric, scope, ranking rule, and date
reference are all explicit or settled by the business definitions below (or the query is
a literal lookup).

Reply with one JSON object and nothing else, with these keys:
confidence (0 to 1), needs_confirmation (boolean), paraphrased_spec (string),
assumptions_made (list of strings), clarifying_choices (list of strings or null),
resolved_query (string: the question restated precisely, keeping the requested output columns).

{context}"""


def parse_interpretation(text: str) -> IntentInterpretation | None:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        return IntentInterpretation.model_validate(json.loads(text[start:end + 1]))
    except (json.JSONDecodeError, ValidationError):
        return None


# ------------------------------------------------------- literal/case mismatch
def _fold(value: str) -> str:
    text = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return "".join(w for w in re.split(r"[^a-z0-9]+", text.lower()) if w != "and")


def literal_mismatches(tree: exp.Expression, db_path: Path | None) -> list[str]:
    """Find `column = 'x'` / `column IN (...)` where 'x' is not a stored value but a
    differently written version of it is. No such evidence means no repair."""
    pairs: list[tuple[exp.Column, str]] = []
    for node in tree.find_all(exp.EQ, exp.In):
        if node.find_ancestor(exp.Not):
            continue
        if isinstance(node, exp.EQ):
            sides = (node.this, node.expression)
            col = next((s for s in sides if isinstance(s, exp.Column)), None)
            values = [s for s in sides if isinstance(s, exp.Literal)]
        else:
            col = node.this if isinstance(node.this, exp.Column) else None
            values = [v for v in node.expressions if isinstance(v, exp.Literal)]
        if col is not None:
            pairs += [(col, v.this) for v in values if v.is_string]
    if not pairs:
        return []

    tables = [t for t in tree.find_all(exp.Table) if t.name.lower() in ALLOWED_TABLES]
    aliases = {t.alias_or_name.lower(): t.name.lower() for t in tables}
    hints: list[str] = []
    con = connect_readonly(db_path)
    try:
        types = {(t, c): d for t, c, d in con.execute(
            "SELECT table_name, column_name, data_type FROM information_schema.columns").fetchall()}
        for col, literal in pairs:
            name, qualifier = col.name.lower(), col.table.lower()
            candidates = [aliases[qualifier]] if qualifier in aliases else sorted(set(aliases.values()))
            stored: set[str] = set()
            for table in candidates:
                if types.get((table, name)) == "VARCHAR":  # names come from the catalog
                    stored |= {r[0] for r in con.execute(
                        f'SELECT DISTINCT "{name}" FROM "{table}"').fetchall() if r[0] is not None}
            if literal in stored:
                continue
            near = sorted(v for v in stored if _fold(v) == _fold(literal) and _fold(literal))
            if near:
                hints.append(f"Column {name} has no value '{literal}'. Stored spelling: "
                             + ", ".join(f"'{v}'" for v in near[:3]))
    finally:
        con.close()
    return hints


def looks_empty(rows: list[tuple], truncated: bool) -> bool:
    """No rows, or a single all-zero/NULL row (what COUNT/SUM return on no match)."""
    if truncated:
        return False
    return not rows or (len(rows) == 1 and all(v is None or v == 0 for v in rows[0]))


# ------------------------------------------------------------------ explanation
def explain(tree: exp.Expression, interpretation: dict | None) -> str:
    def uniq(items):
        return list(dict.fromkeys(items))

    ctes = {c.alias_or_name for c in tree.find_all(exp.CTE)}
    tables = uniq(t.name for t in tree.find_all(exp.Table) if t.name and t.name not in ctes)
    filters = uniq(w.this.sql("duckdb") for w in tree.find_all(exp.Where))
    groups = uniq(e.sql("duckdb") for g in tree.find_all(exp.Group) for e in g.expressions)
    parts = []
    if interpretation:
        parts.append(interpretation["paraphrased_spec"].rstrip(".") + ".")
    parts.append(f"Reads {', '.join(tables) or 'no tables'}.")
    if filters:
        parts.append(f"Keeps rows where {'; '.join(filters)}.")
    if groups:
        parts.append(f"Grouped by {', '.join(groups)}.")
    order, limit = tree.args.get("order"), tree.args.get("limit")
    if order:
        parts.append(f"Sorted by {', '.join(e.sql('duckdb') for e in order.expressions)}.")
    if limit:
        parts.append(f"Limited to {limit.expression.sql('duckdb')} rows.")
    return " ".join(parts)


def _plain(value):
    """Checkpoint state holds JSON-safe values only."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    return value if value is None or isinstance(value, (bool, int, float, str)) else str(value)


# ------------------------------------------------------------------------ nodes
class Nodes:
    def __init__(self, llm: LLMClient, variant: Variant, db_path: Path | None = None):
        self.llm, self.variant, self.db_path = llm, variant, db_path
        con = connect_readonly(db_path)
        try:
            schema = schema_text(con)
        finally:
            con.close()
        self.system = system_prompt(schema, "semantic" if variant.semantic else "schema")

    def _call(self, state: AgentState, system: str, user: str) -> tuple[str, dict]:
        r = self.llm.complete(system, user)
        return r.text, {
            "llm_calls": state["llm_calls"] + 1,
            "prompt_tokens": state["prompt_tokens"] + (r.prompt_tokens or 0),
            "completion_tokens": state["completion_tokens"] + (r.completion_tokens or 0),
            "llm_latency_s": state["llm_latency_s"] + r.latency_s,
        }

    def interpret(self, state: AgentState) -> dict:
        if not self.variant.gate:
            return {}
        hits = rule_hits(state["question"])
        text, usage = self._call(state, GATE_PROMPT.format(context=self.system.split("\n\n", 1)[1]),
                                 state["question"])
        parsed = parse_interpretation(text)
        reasons = [reason for reason, _ in hits]
        sources = ["rule"] if hits else []
        if parsed is None:
            usage["warnings"] = state["warnings"] + ["Intent reply was not valid JSON; only rules applied."]
        elif parsed.needs_confirmation or parsed.confidence < MIN_CONFIDENCE:
            reasons.append("model found the question ambiguous")
            sources.append("llm")
        interpretation = parsed or IntentInterpretation(
            confidence=0.0, needs_confirmation=bool(hits), paraphrased_spec=state["question"],
            resolved_query=state["question"])
        if reasons:
            choices = interpretation.clarifying_choices or [c for _, cs in hits for c in cs]
            interpretation = interpretation.model_copy(
                update={"needs_confirmation": True, "clarifying_choices": choices})
        return usage | {"interpretation": interpretation.model_dump(), "gate_reasons": reasons,
                        "gate_source": "+".join(sources) or None}

    def confirm(self, state: AgentState) -> dict:
        """Separate from interpret: LangGraph re-runs the interrupted node on
        resume, and this way the LLM is not called a second time."""
        if not state.get("gate_reasons"):
            return {}  # clear question: the generator gets the user's own words
        spec = state["interpretation"]
        payload = ClarificationRequired(
            question=state["question"], paraphrased_spec=spec["paraphrased_spec"],
            reasons=state["gate_reasons"], choices=spec["clarifying_choices"] or [],
            assumptions=spec["assumptions_made"]).model_dump()
        if state["caller_type"] == "llm":
            return {"status": "clarification_required", "clarification": payload}

        reply = interrupt(payload)
        action = reply.get("action") if isinstance(reply, dict) else None
        if action == "approve":
            return {"resolved_query": spec["resolved_query"]}
        if action == "choose" and reply.get("choice"):
            return {"resolved_query": f"{state['question']}\nUser's clarification: {reply['choice']}"}
        if action == "edit" and reply.get("text"):
            return {"resolved_query": reply["text"]}
        return {"status": "cancelled"}

    def generate(self, state: AgentState) -> dict:
        user = state["resolved_query"]
        if state["error"]:
            user += (f"\n\nYour previous query:\n{state['sql']}\n\nProblem:\n{state['error']}\n"
                     "Return a corrected query. SQL only.")
        text, usage = self._call(state, self.system, user)
        retries = state["retries"] + (1 if state["error"] else 0)
        return usage | {"sql": extract_sql(text), "retries": retries}

    def guard(self, state: AgentState) -> dict:
        try:
            validate(state["sql"])
        except GuardrailError as e:
            return self._failure(state, f"Guardrail: {e}", e.repairable)
        return {"error": None}

    def execute(self, state: AgentState) -> dict:
        sql = state["sql"]
        try:
            columns, rows, truncated = execute_validated(sql, self.db_path)
        except Exception as e:  # DuckDB errors and timeouts feed the repair loop
            return self._failure(state, f"{type(e).__name__}: {e}"[:1500], True)

        tree = validate(sql)
        warnings = list(state["warnings"])
        if self.variant.repair and looks_empty(rows, truncated):
            hints = literal_mismatches(tree, self.db_path)
            repeated = any(a["sql"] == sql for a in state["attempts"])
            if hints and state["retries"] < MAX_RETRIES and not repeated:
                return self._failure(state, "Empty result, probably from a literal mismatch. "
                                     + " ".join(hints), True)
            warnings += hints
        return {
            "status": "ok", "error": None, "columns": columns,
            "rows": [[_plain(v) for v in row] for row in rows], "truncated": truncated,
            "warnings": warnings, "explanation": explain(tree, state.get("interpretation")),
            "attempts": state["attempts"] + [{"sql": sql, "error": None}],
        }

    def _failure(self, state: AgentState, error: str, repairable: bool) -> dict:
        update = {"error": error, "repairable": repairable,
                  "attempts": state["attempts"] + [{"sql": state["sql"], "error": error}]}
        if not (self.variant.repair and repairable and state["retries"] < MAX_RETRIES):
            update["status"] = "failed"
        return update

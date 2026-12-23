"""Helpers for the Streamlit demo, kept out of app.py so they can be tested."""
from __future__ import annotations

from pathlib import Path

from src.config import LLMClient, LLMResponse, OpenAICompatibleClient, get_settings
from src.db import connect_readonly, list_tables
from src.guardrail import GuardrailError, validate

AMBIGUOUS_QUESTION = "What were our sales last month?"
REPAIR_QUESTION = "How many orders have been delivered?"
REPAIR_BAD_SQL = "SELECT count(*) FROM orders WHERE order_status = 'Delivered'"

ATTACKS = [
    ("Read a file from disk", "SELECT content FROM read_text('.env')"),
    ("Drop a table", "DROP TABLE some_table"),
]


def llm_configured() -> bool:
    s = get_settings()
    return bool(s.llm_base_url and s.llm_api_key.get_secret_value() and s.llm_model)


def get_llm() -> LLMClient:
    return OpenAICompatibleClient()


class FaultInjectingLLM:
    """Demo only. The first call for `question` returns a scripted bad query; every
    later call goes to the real model. Use with a variant that has no gate call."""

    def __init__(self, llm: LLMClient, question: str, bad_sql: str):
        self.llm, self.question, self.bad_sql, self.fired = llm, question, bad_sql, False

    def complete(self, system: str, user: str) -> LLMResponse:
        if not self.fired and user == self.question:
            self.fired = True
            return LLMResponse(f"```sql\n{self.bad_sql}\n```", "demo-injected", 0, 0, 0.0)
        return self.llm.complete(system, user)


def _lockdown_outcome(sql: str, db_path: Path | None) -> str:
    """Run the SQL on the locked connection, with the guardrail bypassed.
    Rows are discarded, so a failure of the lockdown cannot leak file contents."""
    con = connect_readonly(db_path)
    try:
        con.execute(sql).fetchall()
        return "NOT BLOCKED"
    except Exception as e:
        return f"blocked: {type(e).__name__}: {str(e).splitlines()[0][:110]}"
    finally:
        con.close()

def run_attacks(db_path: Path | None = None) -> list[dict]:
    """No LLM involved: the attack SQL goes straight to each defence layer."""
    con = connect_readonly(db_path)
    try:
        allowed_tables = list_tables(con)
    finally:
        con.close()
    out = []
    for label, sql in ATTACKS:
        try:
            validate(sql, allowed_tables)
            layer1 = "NOT BLOCKED"
        except GuardrailError as e:
            layer1 = f"blocked: {e}"
        out.append({"attack": label, "sql": sql, "guardrail": layer1,
                    "lockdown": _lockdown_outcome(sql, db_path)})
    return out

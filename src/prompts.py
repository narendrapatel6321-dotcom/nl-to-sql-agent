"""Prompt building shared by the baseline runner and the graph, so that the
graph's `baseline` and `semantic` variants send the same text as B0 and B1."""
from __future__ import annotations
import re
import yaml
from src.config import ROOT
from pathlib import Path

def schema_text(con) -> str:
    rows = con.execute(
        """SELECT table_name, string_agg(column_name || ' ' || data_type, ', ' ORDER BY ordinal_position)
           FROM information_schema.columns GROUP BY 1 ORDER BY 1""").fetchall()
    return "\n".join(f"{t}({cols})" for t, cols in rows)

def system_prompt(
    schema: str,
    context: str,
    semantic_path: Path | None = None,
) -> str:
    parts = [
        "You write one DuckDB SELECT query that answers the question. "
        "Reply with SQL only. Select exactly the columns the question asks for.",
    ]
    raw = semantic_path.read_text(encoding="utf-8") if semantic_path and semantic_path.exists() else None
    if raw:
        as_of = yaml.safe_load(raw).get("as_of_date")
        if as_of:
            parts.append(f"The data is complete through {as_of}; treat that date as today.")
    parts.append(f"Schema:\n{schema}")
    if context == "semantic" and raw:
        parts.append(f"Business definitions:\n{raw}")
    return "\n\n".join(parts)

def extract_sql(text: str) -> str:
    fence = re.search(r"```(?:sql)?\s*(.*?)```", text, re.S | re.I)
    return (fence.group(1) if fence else text).strip()

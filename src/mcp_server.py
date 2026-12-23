"""Thin MCP stdio wrapper around the agent: two tools, always caller_type="llm".

  uv run mcp dev src/mcp_server.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # so `src` imports work

import yaml
from mcp.server import MCPServer

from src.config import LazyLLMClient, LLMClient
from src.db import connect_readonly
from src.graph import ask, build_graph
from src.nodes import VARIANTS
from src.prompts import schema_text

MAX_QUESTION_CHARS = 2000

def build_server(
    llm: LLMClient | None = None,
    db_path: Path | None = None,
    semantic_path: Path | None = None,
) -> MCPServer:
    server = MCPServer(
        "nl-to-sql-agent",
        instructions=(
            "Read-only analytics over the configured DuckDB database. Call inspect_database_schema "
            "first. query_sql_agent never blocks: if the question is ambiguous it returns status "
            "'clarification_required' with choices, and you ask again with a more precise question."),
    )
    graph = build_graph(llm or LazyLLMClient(), VARIANTS["gate"], db_path, semantic_path)

    @server.tool()
    def inspect_database_schema() -> dict:
        """Compact table schema plus optional business definitions, if configured."""
        con = connect_readonly(db_path)
        try:
            tables = schema_text(con).splitlines()
        finally:
            con.close()
        semantic_layer = (
            yaml.safe_load(semantic_path.read_text(encoding="utf-8"))
            if semantic_path and semantic_path.exists()
            else None
        )
        return {"tables": tables, "semantic_layer": semantic_layer}
      
    @server.tool()
    def query_sql_agent(question: str, thread_id: str | None = None) -> dict:
        """Answer one question with a read-only SQL query. Returns sql, a plain-English
        explanation, rows (capped at 500) and trace metadata, or status 'clarification_required'."""
        question = question.strip()
        if not question or len(question) > MAX_QUESTION_CHARS:
            return {"status": "error", "error": f"question must be 1-{MAX_QUESTION_CHARS} characters"}
        try:
            return ask(graph, question, "llm", thread_id)
        except Exception as e:  # missing .env, provider outage: report, don't crash the server
            return {"status": "error", "error": f"{type(e).__name__}: {str(e)[:300]}"}

    return server



mcp = build_server()  # `mcp dev` looks for a module-level mcp / server / app

if __name__ == "__main__":
    mcp.run()  # stdio; nothing may print to stdout

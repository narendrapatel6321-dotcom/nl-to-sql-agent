"""Deterministic SQL guardrail. It runs before the database sees a query.
The DuckDB lockdown in src/db.py is the second, independent layer."""
from __future__ import annotations

from pathlib import Path

import duckdb
import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from src.db import connect_readonly, run_query

ALLOWED_TABLES = frozenset({
    "customers", "orders", "order_items", "order_payments", "order_reviews",
    "products", "sellers", "geolocation", "category_translation",
})
BLOCKED_FUNCTIONS = frozenset({
    "glob", "query", "query_table", "getenv", "getvariable", "current_setting",
    "sleep_ms", "which_secret",
})
BLOCKED_PREFIXES = ("read_", "parquet_")
FORBIDDEN_NODES = tuple(
    getattr(exp, name) for name in (
        "Insert", "Update", "Delete", "Merge", "Drop", "Create", "Alter", "Attach",
        "Detach", "Copy", "Command", "Set", "Pragma", "Use", "TruncateTable", "Into",
        "LoadData", "Install", "Export", "Grant",
    ) if hasattr(exp, name)
)


class GuardrailError(ValueError):
    def __init__(self, message: str, repairable: bool = False):
        super().__init__(message)
        self.repairable = repairable  # True for syntax mistakes, never for policy


def validate(sql: str, allowed_tables: frozenset[str] = ALLOWED_TABLES) -> exp.Expression:
    """Return the parsed query, or raise GuardrailError."""
    try:
        parsed = sqlglot.parse(sql, read="duckdb")
    except (SqlglotError, RecursionError) as e:
        raise GuardrailError(f"SQL did not parse: {e}", repairable=True) from e
    statements = [s for s in parsed if s is not None and not isinstance(s, exp.Semicolon)]
    if len(statements) != 1:
        raise GuardrailError(f"Exactly one statement is allowed, got {len(statements)}")

    tree = statements[0]
    root = tree
    while isinstance(root, exp.Subquery):
        root = root.this
    if not isinstance(root, (exp.Select, exp.SetOperation)):
        raise GuardrailError(f"Only SELECT / WITH queries are allowed, got {type(root).__name__}")

    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise GuardrailError(f"Forbidden operation: {type(node).__name__}")
        if isinstance(node, exp.Func):
            name = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()
            if name in BLOCKED_FUNCTIONS or name.startswith(BLOCKED_PREFIXES):
                raise GuardrailError(f"Forbidden function: {name}")
        if isinstance(node, exp.Table):
            if isinstance(node.this, exp.GenerateSeries):  # range / generate_series
                continue
            name = node.name.lower()
            if (not isinstance(node.this, exp.Identifier)
                    or node.catalog or node.db.lower() not in ("", "main")
                    or name not in allowed_tables | ctes):
                raise GuardrailError(f"Table or table function not allowed: {node.sql('duckdb')}")

    # The original text is what gets executed, so DuckDB's own parser must agree.
    try:
        own = duckdb.extract_statements(sql)
    except duckdb.Error as e:
        raise GuardrailError(f"SQL did not parse: {e}", repairable=True) from e
    if len(own) != 1 or own[0].type != duckdb.StatementType.SELECT:
        raise GuardrailError("DuckDB does not read this as a single SELECT")
    return tree


def execute_validated(
    sql: str, db_path: Path | None = None, timeout_s: float | None = None,
    max_rows: int | None = None,
) -> tuple[list[str], list[tuple], bool]:
    """Run SQL that has passed validate() on a fresh locked-down connection.
    Rows are capped with fetchmany; the SQL is never rewritten with LIMIT."""
    con = connect_readonly(db_path)
    try:
        return run_query(con, sql, timeout_s=timeout_s, max_rows=max_rows)
    finally:
        con.close()


def safe_execute(sql: str, db_path: Path | None = None, **limits):
    validate(sql)
    return execute_validated(sql, db_path, **limits)

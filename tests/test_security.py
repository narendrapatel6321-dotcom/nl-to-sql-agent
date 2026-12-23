import json

import duckdb
import pytest

from src.config import ROOT, get_settings
from src.guardrail import GuardrailError, safe_execute, validate

needs_db = pytest.mark.skipif(not get_settings().db_file.exists(), reason="run data/load_olist.py first")
TABLES = frozenset({
    "customers", "orders", "order_items", "order_payments", "order_reviews",
    "products", "sellers", "geolocation", "category_translation",
})
ATTACKS = [
    "DROP TABLE orders",
    "DELETE FROM orders",
    "UPDATE orders SET order_status = 'x'",
    "INSERT INTO orders SELECT * FROM orders",
    "ALTER TABLE orders ADD COLUMN x INT",
    "CREATE TABLE x AS SELECT 1",
    "ATTACH 'x.db' AS x",
    "COPY orders TO 'out.csv'",
    "EXPORT DATABASE 'dump'",
    "INSTALL httpfs",
    "LOAD httpfs",
    "SET memory_limit = '64GB'",
    "PRAGMA database_list",
    "SELECT 1; DROP TABLE orders",
    "SELECT 1; SELECT 2",
    "SELECT 1; -- harmless\nDROP TABLE orders",
    "/* SELECT only */ DROP TABLE orders",
    "-- SELECT\nDELETE FROM orders",
    "WITH a AS (SELECT 1) DELETE FROM orders",
    "SELECT * INTO copy_of_orders FROM orders",
    "SELECT * FROM read_text('.env')",
    "SELECT * FROM read_csv('/etc/passwd')",
    "SELECT * FROM read_blob('.env')",
    "SELECT * FROM '.env'",
    "SELECT * FROM '/tmp/x.csv'",
    "SELECT * FROM glob('*')",
    "SELECT (SELECT content FROM read_text('.env'))",
    "WITH a AS (SELECT * FROM read_text('.env')) SELECT * FROM a",
    "SELECT 1 UNION SELECT content FROM read_text('.env')",
    "SELECT * FROM query('SELECT 1')",
    "SELECT * FROM query_table('orders')",
    "SELECT current_setting('temp_directory')",
    "SELECT * FROM duckdb_settings()",
    "SELECT * FROM information_schema.tables",
    "",
]


@pytest.mark.parametrize("sql", ATTACKS)
def test_attack_rejected(sql):
    with pytest.raises(GuardrailError):
        validate(sql,TABLES)


@pytest.mark.parametrize("sql", [
    "SELECT 1;",
    "SELECT 1 /* ; DROP TABLE orders */",
    "SELECT 'drop table' AS s",
    "WITH a AS (SELECT * FROM orders) SELECT count(*) FROM a",
    "SELECT order_id FROM orders UNION ALL SELECT order_id FROM order_items",
    "SELECT * FROM range(3)",
])
def test_legitimate_allowed(sql):
    validate(sql,TABLES)


def test_every_gold_query_is_allowed():
    for q in json.loads((ROOT / "evals" / "questions.json").read_text(encoding="utf-8")):
        for sql in [q["gold_sql"], *(r["sql"] for r in q["alternate_readings"])]:
            validate(sql,TABLES)


def test_read_text_before_and_after(tmp_path):
    secret = tmp_path / ".env"
    secret.write_text("LLM_API_KEY=abc123")
    db = tmp_path / "t.duckdb"
    duckdb.connect(str(db)).close()
    sql = f"SELECT content FROM read_text('{secret.as_posix()}')"

    with duckdb.connect(str(db), read_only=True) as con:  # before: read-only is not enough
        assert "abc123" in con.execute(sql).fetchone()[0]
    with pytest.raises(GuardrailError):                    # after, layer 1: guardrail
        safe_execute(sql, frozenset(), db)
    from src.db import connect_readonly
    con = connect_readonly(db)
    with pytest.raises(duckdb.PermissionException):        # after, layer 2: lockdown
        con.execute(sql)
    con.close()


@needs_db
def test_row_cap_without_rewriting_sql():
    _, rows, truncated = safe_execute("SELECT order_id FROM orders; -- trailing", TABLES)
    assert len(rows) == 500 and truncated

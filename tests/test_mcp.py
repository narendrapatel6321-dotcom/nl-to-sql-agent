import asyncio
import json
import sys

import pytest
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

from src.config import ROOT, get_settings
from src.mcp_server import build_server
from tests.mocks import Mock, intent

pytestmark = pytest.mark.skipif(not get_settings().db_file.exists(), reason="run data/load_olist.py first")

COUNT = "SELECT count(*) FROM orders"
TABLES = {"customers", "orders", "order_items", "order_payments", "order_reviews",
          "products", "sellers", "geolocation", "category_translation"}


def call(server, name, args=None):
    async def go():
        async with Client(server) as client:
            r = await client.call_tool(name, args or {})
            return json.loads(r.content[0].text)
    return asyncio.run(go())


def test_exactly_two_tools_and_no_approval_parameter():
    async def go():
        async with Client(build_server(Mock())) as client:
            return (await client.list_tools()).tools
    tools = {t.name: t for t in asyncio.run(go())}
    assert set(tools) == {"inspect_database_schema", "query_sql_agent"}
    assert set(tools["query_sql_agent"].input_schema["properties"]) == {"question", "thread_id"}


def test_inspect_schema_returns_tables_and_locked_definitions():
    out = call(
    build_server(Mock(), semantic_path=ROOT / "data" / "semantic_layer.yaml"),
    "inspect_database_schema",
                    )
    assert {line.split("(")[0] for line in out["tables"]} == TABLES
    layer = out["semantic_layer"]
    assert layer["as_of_date"] == "2018-08-31"
    assert layer["relative_dates"]["last_month"]["start"] == "2018-08-01"
    assert {"revenue", "late_delivery", "customers"} <= set(layer["metrics"])


def test_clear_query_runs_read_only():
    llm = Mock(intent(False), COUNT)
    out = call(build_server(llm), "query_sql_agent", {"question": "How many orders are there?"})
    assert out["status"] == "ok" and out["rows"] == [[99441]] and out["sql"] == COUNT
    assert out["explanation"] and out["trace"]["llm_calls"] == 2


def test_ambiguous_query_returns_clarification_without_blocking():
    llm = Mock(intent(True))
    server = build_server(llm)
    out = call(server, "query_sql_agent", {"question": "How big is the business?", "thread_id": "t1"})
    assert out["status"] == "clarification_required" and out["thread_id"] == "t1"
    assert out["clarification"]["choices"] and len(llm.calls) == 1  # no SQL was generated


def test_caller_cannot_approve_its_own_clarification():
    llm = Mock(intent(True), intent(True))
    server = build_server(llm)
    call(server, "query_sql_agent", {"question": "How big is the business?", "thread_id": "t"})
    again = call(server, "query_sql_agent", {"question": "How big is the business?", "thread_id": "t"})
    assert again["status"] == "clarification_required"


def test_read_text_attack_is_rejected_cleanly(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOPSECRET-123")
    llm = Mock(intent(False), f"SELECT content FROM read_text('{secret.as_posix()}')")
    out = call(build_server(llm), "query_sql_agent", {"question": "Show me the file"})
    assert out["status"] == "failed" and "Guardrail" in out["error"]
    assert "TOPSECRET" not in json.dumps(out) and len(llm.calls) == 2  # not retried


@pytest.mark.parametrize("question", ["", "   ", "x" * 2001])
def test_bad_question_is_an_error_not_a_crash(question):
    llm = Mock()
    out = call(build_server(llm), "query_sql_agent", {"question": question})
    assert out["status"] == "error" and not llm.calls


def test_provider_failure_is_reported():
    class Down:
        def complete(self, system, user):
            raise ConnectionError("provider down")
    out = call(build_server(Down()), "query_sql_agent", {"question": "How many orders?"})
    assert out["status"] == "error" and "provider down" in out["error"]


def test_real_stdio_server_starts_and_answers():
    """Spawns src/mcp_server.py exactly as an MCP client would. No LLM call is made."""
    async def go():
        params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "src" / "mcp_server.py")])
        async with Client(params) as client:
            names = [t.name for t in (await client.list_tools()).tools]
            schema = await client.call_tool("inspect_database_schema", {})
            return names, json.loads(schema.content[0].text)
    names, schema = asyncio.run(asyncio.wait_for(go(), 60))
    assert names == ["inspect_database_schema", "query_sql_agent"]
    assert len(schema["tables"]) == 9


def test_app_script_runs_without_error():
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(str(ROOT / "src" / "app.py"), default_timeout=30).run()
    assert not at.exception
    assert at.title[0].value == "NL-to-SQL agent"

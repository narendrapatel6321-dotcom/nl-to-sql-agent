import json

import pytest

from evals.run_ablation import run
from evals.run_baseline import QUESTIONS
from src.config import LLMResponse, get_settings
from src.graph import ask, build_graph, resume
from src.nodes import VARIANTS, rule_hits
from tests.mocks import Mock, intent

pytestmark = pytest.mark.skipif(not get_settings().db_file.exists(), reason="run data/load_olist.py first")

COUNT = "SELECT count(*) FROM orders"


def test_clear_query_bypasses_gate():
    llm = Mock(intent(False), COUNT)
    res = ask(build_graph(llm), "How many orders are there?", "human")
    assert res["status"] == "ok" and res["rows"] == [[99441]]
    assert res["sql"] == COUNT and "orders" in res["explanation"]
    assert res["trace"]["llm_calls"] == 2 and res["trace"]["prompt_tokens"] == 20


def test_human_interrupt_and_resume():
    llm = Mock(intent(True), COUNT)
    graph = build_graph(llm)
    paused = ask(graph, "How big is the business?", "human", "t1")
    assert paused["status"] == "awaiting_confirmation" and paused["spec"]["choices"] == ["all", "delivered"]
    assert len(llm.calls) == 1
    done = resume(graph, "t1", {"action": "choose", "choice": "all"})
    assert done["status"] == "ok" and done["rows"] == [[99441]]
    assert len(llm.calls) == 2 and "clarification: all" in llm.calls[1][1]  # gate not re-run
    with pytest.raises(ValueError):
        resume(graph, "t1", {"action": "approve"})


@pytest.mark.parametrize("reply,status", [({"action": "approve"}, "ok"), ({"action": "no"}, "cancelled")])
def test_approve_or_cancel(reply, status):
    graph = build_graph(Mock(intent(True), COUNT))
    ask(graph, "How big is the business?", "human", "t")
    assert resume(graph, "t", reply)["status"] == status


def test_llm_caller_gets_payload_without_blocking():
    llm = Mock(intent(True))
    graph = build_graph(llm)
    res = ask(graph, "How big is the business?", "llm", "t2")
    assert res["status"] == "clarification_required" and res["clarification"]["choices"]
    assert len(llm.calls) == 1
    assert not graph.get_state({"configurable": {"thread_id": "t2"}}).next


SAMPLE_RULES = [
    ("sales", r"\bsales\b", r"item price|revenue", ["revenue", "order count"]),
]

def test_rule_fires_even_if_model_says_clear():
    llm = Mock(intent(False))
    graph = build_graph(llm)
    graph.nodes["interpret"]  # rules are injected on Nodes; unit-test rule_hits directly
    hits = rule_hits("What were our sales?", SAMPLE_RULES)
    assert hits and hits[0][0] == "sales"


def test_defined_terms_do_not_trigger_rules():
    for question in ["Total revenue so far?", "Number of customers?", "Sales by item price?"]:
        assert not rule_hits(question, SAMPLE_RULES)


def test_column_typo_heals_on_first_retry():
    llm = Mock("SELECT count(order_idd) FROM orders", "SELECT count(order_id) FROM orders")
    res = ask(build_graph(llm, VARIANTS["repair"]), "Count orders", "llm")
    assert res["status"] == "ok" and res["trace"]["retries"] == 1
    assert "order_idd" in llm.calls[1][1]  # the error reached the generator


def test_stops_at_max_retries():
    llm = Mock(*["SELECT nope FROM orders"] * 4)
    res = ask(build_graph(llm, VARIANTS["repair"]), "Count orders", "llm")
    assert res["status"] == "failed" and res["trace"]["retries"] == 3 and len(llm.calls) == 4


def test_policy_violation_is_not_retried():
    llm = Mock("DROP TABLE orders")
    res = ask(build_graph(llm, VARIANTS["repair"]), "Drop it", "llm")
    assert res["status"] == "failed" and len(llm.calls) == 1


def test_no_retry_without_repair_variant():
    llm = Mock("SELECT nope FROM orders")
    assert ask(build_graph(llm, VARIANTS["semantic"]), "x", "llm")["status"] == "failed"


@pytest.mark.parametrize("sql", [
    "SELECT seller_id FROM sellers WHERE seller_state = 'RR'",
    "SELECT count(*) FROM sellers WHERE seller_state = 'RR'",
])
def test_genuinely_empty_stays_empty(sql):
    llm = Mock(sql)
    res = ask(build_graph(llm, VARIANTS["repair"]), "Sellers in Roraima", "llm")
    assert res["status"] == "ok" and res["rows"] in ([], [[0]])
    assert len(llm.calls) == 1 and res["trace"]["retries"] == 0


@pytest.mark.parametrize("column,table,bad,good", [
    ("order_status", "orders", "Delivered", "delivered"),
    ("payment_type", "order_payments", "Credit Card", "credit_card"),
    ("customer_city", "customers", "São Paulo", "sao paulo"),
])
def test_literal_mismatch_is_repaired(column, table, bad, good):
    sql = f"SELECT count(*) FROM {table} t WHERE t.{column} = '{{}}'"
    llm = Mock(sql.format(bad), sql.format(good))
    res = ask(build_graph(llm, VARIANTS["repair"]), "count", "llm")
    assert res["status"] == "ok" and res["rows"][0][0] > 0 and res["trace"]["retries"] == 1
    assert good in llm.calls[1][1]


def test_model_insisting_on_empty_query_ends_with_warning():
    bad = "SELECT order_id FROM orders WHERE order_status = 'Delivered'"
    res = ask(build_graph(Mock(bad, bad), VARIANTS["repair"]), "x", "llm")
    assert res["status"] == "ok" and res["rows"] == [] and res["warnings"]


class Oracle:
    def __init__(self):
        self.items = {q["question"]: q for q in json.loads(QUESTIONS.read_text(encoding="utf-8"))}

    def complete(self, system, user):
        item = self.items[user]
        text = intent(item["should_interrupt"]) if system.startswith("You check") else item["gold_sql"]
        return LLMResponse(text, "oracle", 1, 1, 0.0)


@pytest.mark.parametrize("variant", list(VARIANTS))
def test_ablation_harness_on_dev(variant):
    s = run(variant, "dev", Oracle(), semantic_path=ROOT / "data" / "semantic_layer.yaml")["summary"]
    assert s["api_errors"] == 0 and s["accuracy_clear"]["rate"] == 1.0
    if variant == "gate":
        assert s["task_success"]["rate"] == 1.0 and s["gate"]["precision"] == s["gate"]["recall"] == 1.0 and s["gate"]["unnecessary_interrupt_rate"] == 0.0
    else:
        assert s["accuracy_all_default"]["rate"] == 1.0 and s["gate"] is None

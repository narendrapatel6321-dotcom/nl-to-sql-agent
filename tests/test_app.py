import pytest
from streamlit.testing.v1 import AppTest

from src import demo
from src.config import ROOT, get_settings
from tests.mocks import Mock, intent

pytestmark = pytest.mark.skipif(not get_settings().db_file.exists(), reason="run data/load_olist.py first")

COUNT = "SELECT count(*) FROM orders"


def app(monkeypatch, llm=None, configured=True):
    monkeypatch.setattr(demo, "llm_configured", lambda: configured)
    monkeypatch.setattr(demo, "get_llm", lambda: llm)
    return AppTest.from_file(str(ROOT / "src" / "app.py"), default_timeout=30).run()


def text(at):
    return " ".join(str(e.value) for e in [*at.markdown, *at.caption, *at.code, *at.success, *at.error, *at.info, *at.warning])


def test_without_llm_only_the_attack_demo_is_enabled(monkeypatch):
    at = app(monkeypatch, configured=False)
    assert at.warning and at.button("ask").disabled and at.button("demo_repair").disabled
    assert not at.button("demo_attack").disabled


def test_attack_demo_shows_both_layers_blocking(monkeypatch):
    at = app(monkeypatch, configured=False)
    at.button("demo_attack").click().run()
    assert not at.exception
    table = at.table[0].value
    assert len(table) == 2
    assert table["Layer 1: sqlglot guardrail"].str.startswith("blocked").all()
    assert table["Layer 2: DuckDB lockdown"].str.startswith("blocked").all()


def test_ambiguous_demo_pauses_then_approve_runs(monkeypatch):
    llm = Mock(intent(True), COUNT)
    at = app(monkeypatch, llm)
    at.button("demo_ambiguous").click().run()
    assert not at.exception and at.button("approve") is not None and at.button("cancel") is not None
    assert len(llm.calls) == 1  # paused before any SQL was generated
    at.button("approve").click().run()
    assert not at.exception and at.success and COUNT in text(at)
    assert at.dataframe[0].value.iloc[0, 0] == 99441


def test_ambiguous_demo_cancel(monkeypatch):
    llm = Mock(intent(True))
    at = app(monkeypatch, llm)
    at.button("demo_ambiguous").click().run()
    at.button("cancel").click().run()
    assert any("Cancelled" in i.value for i in at.info) and len(llm.calls) == 1


def test_repair_demo_injects_fault_then_real_model_fixes(monkeypatch):
    good = "SELECT count(*) FROM orders WHERE order_status = 'delivered'"
    llm = Mock(good)  # only the retry reaches the model
    at = app(monkeypatch, llm)
    at.button("demo_repair").click().run()
    assert not at.exception and at.success
    assert at.dataframe[0].value.iloc[0, 0] == 96478
    assert len(llm.calls) == 1 and "Stored spelling: 'delivered'" in llm.calls[0][1]
    assert any(m.label == "Retries" and m.value == "1 / 3" for m in at.metric)


def test_provider_error_is_shown_not_raised(monkeypatch):
    class Down:
        def complete(self, system, user):
            raise ConnectionError("provider down")
    at = app(monkeypatch, Down())
    at.text_input("question").set_value("How many orders?")
    at.button("ask").click().run()
    assert not at.exception and any("provider down" in e.value for e in at.error)

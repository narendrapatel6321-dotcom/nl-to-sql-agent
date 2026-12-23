import json
from collections import Counter

import pytest

from evals.run_baseline import QUESTIONS, execute, run
from evals.scorer import results_match
from src.config import ROOT, LLMResponse, get_settings

ITEMS = json.loads(QUESTIONS.read_text(encoding="utf-8"))
needs_db = pytest.mark.skipif(not get_settings().db_file.exists(), reason="run data/load_olist.py first")


def test_split_shape():
    assert len(ITEMS) == 60
    assert Counter(q["split"] for q in ITEMS) == {"dev": 20, "test": 40}
    assert Counter(q["bucket"] for q in ITEMS) == {
        "clear_single": 10, "clear_join": 12, "grain": 10, "ambiguous": 14,
        "looks_ambiguous": 6, "empty": 4, "literal": 4}
    assert len({q["question"] for q in ITEMS}) == 60


@needs_db
@pytest.mark.parametrize("item", ITEMS, ids=lambda q: q["id"])
def test_gold(item):
    cols, rows, truncated = execute(item["gold_sql"])
    assert not truncated
    assert (len(rows) == 0) == (item["bucket"] == "empty")
    assert not rows or any(v is not None for v in rows[0])
    for reading in item["alternate_readings"]:
        r_cols, r_rows, _ = execute(reading["sql"])
        assert len(r_cols) == len(cols) and r_rows, reading["label"]
        # a reading that returns the default's result is not a real ambiguity
        if item["bucket"] == "ambiguous":
            assert not results_match(rows, r_rows, len(cols), len(r_cols), item["ordered"]), reading["label"]


def test_scorer():
    assert results_match([(1, "a"), (2, "b")], [("b", 2.001), ("a", 1)], 2, 2, ordered=False)
    assert not results_match([(1,), (2,)], [(2,), (1,)], 1, 1, ordered=True)
    assert not results_match([(1,)], [(1, 2)], 1, 2, ordered=False)
    assert not results_match([], [], 1, 2, ordered=False)
    assert not results_match([(1,), (1,)], [(1,), (2,)], 1, 1, ordered=False)


@needs_db
@pytest.mark.parametrize("split", ["dev", "test"])
def test_runner_with_oracle(split):
    gold = {q["question"]: q["gold_sql"] for q in ITEMS}

    class Oracle:
        def complete(self, system, user):
            return LLMResponse(f"```sql\n{gold[user]}\n```", "oracle", 1, 1, 0.0)

    report = run(split, "semantic", Oracle(), semantic_path=ROOT / "data" / "semantic_layer.yaml")
    assert report["summary"]["accuracy"] == 1.0
    assert ("sql" in report["results"][0]) == (split == "dev")

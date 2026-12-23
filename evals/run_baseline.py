"""Single-prompt baseline: one LLM call per question, no repair, no gate.

  uv run python -m evals.run_baseline                      # B0: schema only, dev
  uv run python -m evals.run_baseline --context semantic   # B1: + semantic layer
  uv run python -m evals.run_baseline --split test         # frozen: aggregates only
"""
from __future__ import annotations

import argparse
import hashlib
import json
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from evals.scorer import results_match, wilson
from src.config import ROOT, LLMClient, OpenAICompatibleClient
from src.db import connect_readonly, run_query
from src.prompts import extract_sql, schema_text, system_prompt

QUESTIONS = ROOT / "evals" / "questions.json"
RESULTS = ROOT / "evals" / "results"


def execute(sql: str, db_path: Path | None = None):
    """Fresh connection per query, so nothing carries over between questions."""
    con = connect_readonly(db_path)
    try:
        return run_query(con, sql)
    finally:
        con.close()

def evaluate(item: dict, system: str, llm: LLMClient, db_path: Path | None = None) -> dict:
    out = {"id": item["id"], "bucket": item["bucket"], "correct": False, "any_reading": False}
    try:
        reply = llm.complete(system, item["question"])
    except Exception as e:  # provider failure: not a model error
        return out | {"status": "api_error", "error": str(e)[:300]}
    out |= {"sql": extract_sql(reply.text), "model": reply.model, "latency_s": reply.latency_s,
            "prompt_tokens": reply.prompt_tokens, "completion_tokens": reply.completion_tokens}
    try:
        cols, rows, truncated = execute(out["sql"], db_path)
    except Exception as e:
        return out | {"status": "exec_error", "error": str(e)[:300]}

    def matches(gold_sql: str) -> bool:
        g_cols, g_rows, _ = execute(gold_sql, db_path)
        return not truncated and results_match(g_rows, rows, len(g_cols), len(cols), item["ordered"])

    out["correct"] = matches(item["gold_sql"])
    out["any_reading"] = out["correct"] or any(matches(r["sql"]) for r in item["alternate_readings"])
    return out | {"status": "executed"}


def summarise(results: list[dict]) -> dict:
    scored = [r for r in results if r["status"] != "api_error"]
    n = len(scored)
    k = sum(r["correct"] for r in scored)
    lat = sorted(r["latency_s"] for r in scored)
    buckets = defaultdict(list)
    for r in scored:
        buckets[r["bucket"]].append(r["correct"])
    amb = [r for r in scored if r["bucket"] == "ambiguous"]
    tokens = [(r["prompt_tokens"] or 0) + (r["completion_tokens"] or 0) for r in scored]
    return {
        "n": n,
        "api_errors": len(results) - n,
        "accuracy": k / n if n else None,
        "wilson_95": wilson(k, n),
        "exec_error_rate": sum(r["status"] == "exec_error" for r in scored) / n if n else None,
        # ran fine, but matched no acceptable reading
        "silent_wrong_rate": sum(r["status"] == "executed" and not r["any_reading"] for r in scored) / n if n else None,
        "ambiguous_default": f"{sum(r['correct'] for r in amb)}/{len(amb)}",
        "ambiguous_any_reading": f"{sum(r['any_reading'] for r in amb)}/{len(amb)}",
        "latency_p50_s": statistics.median(lat) if lat else None,
        "latency_p95_s": lat[max(0, -(-95 * len(lat) // 100) - 1)] if lat else None,
        "mean_tokens": statistics.mean(tokens) if tokens else None,
        "by_bucket": {b: f"{sum(v)}/{len(v)}" for b, v in buckets.items()},
    }


def run(
    split: str,
    context: str,
    llm: LLMClient,
    semantic_path: Path | None = None,
    db_path: Path | None = None,
    questions_path: Path = QUESTIONS,
) -> dict:
    items = [q for q in json.loads(questions_path.read_text(encoding="utf-8")) if q["split"] == split]
    con = connect_readonly(db_path)
    try:
        system = system_prompt(schema_text(con), context, semantic_path)
    finally:
        con.close()
    results = []
    for i, item in enumerate(items, 1):
        results.append(evaluate(item, system, llm, db_path))
        print(f"\r{i}/{len(items)}", end="", flush=True)

    print()
    if split == "test":  # keep what paired comparisons need, nothing to tune on
        keep = ("id", "bucket", "status", "correct", "any_reading")
        saved = [{k: r[k] for k in keep} for r in results]
    else:
        saved = results
    return {
        "split": split,
        "context": context,
        "model": next((r["model"] for r in results if "model" in r), None),
        "questions_sha256": hashlib.sha256(questions_path.read_bytes()).hexdigest()[:12],
        "system_sha256": hashlib.sha256(system.encode()).hexdigest()[:12],
        "summary": summarise(results),
        "results": saved,
    }

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=["dev", "test"], default="dev")
    ap.add_argument("--context", choices=["schema", "semantic"], default="schema")
    ap.add_argument("--semantic", type=Path, default=ROOT / "data" / "semantic_layer.yaml")
    ap.add_argument("--db", type=Path, default=None, help="Path to DuckDB file (defaults to .env DB_PATH)")
    ap.add_argument("--questions", type=Path, default=QUESTIONS)
    args = ap.parse_args()
    report = run(args.split, args.context, OpenAICompatibleClient(), args.semantic, args.db, args.questions)
    RESULTS.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = RESULTS / f"baseline_{args.context}_{args.split}_{stamp}.json"
    path.write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))
    if report["summary"]["api_errors"]:
        print("INCOMPLETE: some API calls failed. Re-run before recording these numbers.")
    print(f"saved {path}")

if __name__ == "__main__":
    main()

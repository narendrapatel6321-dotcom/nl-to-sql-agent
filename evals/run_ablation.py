"""Cumulative ablation over the graph.

  uv run python -m evals.run_ablation --variant baseline            # dev
  uv run python -m evals.run_ablation --variant gate --split test   # frozen

The gate variant calls as an "llm" caller: an interrupt is scored, not answered.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from evals.run_baseline import QUESTIONS, RESULTS, execute
from evals.scorer import results_match, wilson
from src.config import LLMClient, OpenAICompatibleClient, ROOT
from src.graph import ask, build_graph
from src.nodes import GATE_PROMPT, VARIANTS

def evaluate(item: dict, graph, db_path: Path | None = None) -> dict:
    out = {"id": item["id"], "bucket": item["bucket"], "should_interrupt": item["should_interrupt"],
           "interrupted": False, "correct": False, "any_reading": False}
    start = time.perf_counter()
    try:
        res = ask(graph, item["question"], "llm")
    except Exception as e:  # provider failure: the graph catches SQL errors itself
        return out | {"status": "api_error", "error": str(e)[:300]}
    trace = res["trace"]
    out |= {"latency_s": time.perf_counter() - start, "retries": trace["retries"],
            "tokens": trace["prompt_tokens"] + trace["completion_tokens"],
            "gate_source": trace["gate_source"], "sql": res.get("sql")}
    if res["status"] == "clarification_required":
        return out | {"status": "clarification", "interrupted": True}
    if res["status"] == "failed":
        return out | {"status": "exec_error", "error": res["error"][:300]}

    # Re-execute for raw types, so scoring is identical to the baseline runner.
    cols, rows, truncated = execute(res["sql"], db_path)

    def matches(gold_sql: str) -> bool:
        g_cols, g_rows, _ = execute(gold_sql, db_path)
        return not truncated and results_match(g_rows, rows, len(g_cols), len(cols), item["ordered"])

    out["correct"] = matches(item["gold_sql"])
    out["any_reading"] = out["correct"] or any(matches(r["sql"]) for r in item["alternate_readings"])
    return out | {"status": "executed"}


def task_success(r: dict) -> bool:
    """Ambiguous: asked. Everything else: did not ask and answered correctly."""
    return r["interrupted"] if r["should_interrupt"] else r["correct"]


def summarise(results: list[dict], gate: bool) -> dict:
    scored = [r for r in results if r["status"] != "api_error"]
    n = len(scored)

    def rate(rows, pred):
        k = sum(map(pred, rows))
        return {"k": k, "n": len(rows), "rate": k / len(rows) if rows else None,
                "wilson_95": wilson(k, len(rows))}

    tp = sum(r["interrupted"] and r["should_interrupt"] for r in scored)
    fp = sum(r["interrupted"] and not r["should_interrupt"] for r in scored)
    fn = sum(not r["interrupted"] and r["should_interrupt"] for r in scored)
    lat = sorted(r["latency_s"] for r in scored)
    buckets = defaultdict(list)
    for r in scored:
        buckets[r["bucket"]].append(task_success(r))
    return {
        "n": n,
        "api_errors": len(results) - n,
        # Same items in every variant: the main paired comparison.
        "accuracy_clear": rate([r for r in scored if not r["should_interrupt"]], lambda r: r["correct"]),
        # Ambiguous scored against the declared default; undefined once the gate can ask.
        "accuracy_all_default": None if gate else rate(scored, lambda r: r["correct"]),
        "task_success": rate(scored, task_success),
        "silent_wrong_rate": sum(r["status"] == "executed" and not r["any_reading"] for r in scored) / n if n else None,
        "exec_error_rate": sum(r["status"] == "exec_error" for r in scored) / n if n else None,
        "gate": {"tp": tp, "fp": fp, "fn": fn,
                 # interrupts on questions that should have been answered / all such questions
                 "unnecessary_interrupt_rate": fp / sum(not r["should_interrupt"] for r in scored)
                 if any(not r["should_interrupt"] for r in scored) else None,
                 "precision": tp / (tp + fp) if tp + fp else None,
                 "recall": tp / (tp + fn) if tp + fn else None} if gate else None,
        "mean_retries": statistics.mean(r["retries"] for r in scored) if n else None,
        "latency_p50_s": statistics.median(lat) if lat else None,
        "latency_p95_s": lat[-(-95 * len(lat) // 100) - 1] if lat else None,
        "mean_tokens": statistics.mean(r["tokens"] for r in scored) if n else None,
        "task_success_by_bucket": {b: f"{sum(v)}/{len(v)}" for b, v in buckets.items()},
    }
def run(
    variant: str,
    split: str,
    llm: LLMClient,
    semantic_path: Path | None = None,
    delay_s: float = 0.0,
    db_path: Path | None = None,
    questions_path: Path = QUESTIONS,
) -> dict:
    items = [q for q in json.loads(questions_path.read_text(encoding="utf-8")) if q["split"] == split]
    graph = build_graph(llm, VARIANTS[variant], db_path=db_path, semantic_path=semantic_path)
    results = []
    for i, item in enumerate(items, 1):
        results.append(evaluate(item, graph, db_path))
        print(f"\r{i}/{len(items)}", end="", flush=True)
        if delay_s > 0 and i < len(items):
            time.sleep(delay_s)
    print()
    keep = ("id", "bucket", "status", "correct", "any_reading", "interrupted")
    return {
        "variant": variant,
        "split": split,
        "questions_sha256": hashlib.sha256(questions_path.read_bytes()).hexdigest()[:12],
        "prompt_sha256": hashlib.sha256((graph.system_prompt + GATE_PROMPT).encode()).hexdigest()[:12],
        "summary": summarise(results, VARIANTS[variant].gate),
        "results": [{k: r[k] for k in keep} for r in results] if split == "test" else results,
    }

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--variant", choices=list(VARIANTS), required=True)
    ap.add_argument("--split", choices=["dev", "test"], default="dev")
    ap.add_argument("--semantic", type=Path, default=ROOT / "data" / "semantic_layer.yaml")
    ap.add_argument("--delay", type=float, default=0.0, help="Seconds to wait between items")
    ap.add_argument("--db", type=Path, default=None, help="Path to DuckDB file (defaults to .env DB_PATH)")
    ap.add_argument("--questions", type=Path, default=QUESTIONS)
    args = ap.parse_args()
    llm = OpenAICompatibleClient()
    report = run(args.variant, args.split, llm, args.semantic, args.delay, args.db, args.questions) | {"model": llm.model}
    RESULTS.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = RESULTS / f"ablation_{args.variant}_{args.split}_{stamp}.json"
    path.write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))
    if report["summary"]["api_errors"]:
        print("INCOMPLETE: some API calls failed. Re-run before recording these numbers.")
    print(f"saved {path}")


if __name__ == "__main__":
    main()

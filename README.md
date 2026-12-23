# Olist NL-to-SQL Agent

![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![DuckDB](https://img.shields.io/badge/DuckDB-read--only-yellow)
![LangGraph](https://img.shields.io/badge/LangGraph-state%20machine-green)
![Status](https://img.shields.io/badge/eval-pending%20live%20run-lightgrey)

A read-only natural-language-to-SQL agent over the Olist e-commerce dataset, built so that every component can be measured: a locked business-definition layer, a bounded repair loop, and an ambiguity gate that asks before it guesses.

## Table of Contents

- [Project Overview](#project-overview)
- [Repo Structure](#repo-structure)
- [Dataset](#dataset)
- [Architecture](#architecture)
- [Evaluation Design](#evaluation-design)
- [Results](#results)
- [Usage](#usage)
- [Reproducibility](#reproducibility)
- [Requirements](#requirements)
- [How to Run](#how-to-run)
- [License](#license)

## Project Overview

**Why.** Text-to-SQL demos usually stop at "the query ran". On real schemas the failures that matter are silent: a join that multiplies payments by the number of items, a revenue figure that quietly includes freight, a filter on `'Delivered'` when the data says `'delivered'`. This project tests whether a small set of deterministic safeguards and one clarification step reduce those failures, and reports by how much.

**What.** A five-node LangGraph pipeline (`interpret -> confirm -> generate -> guard -> execute`) with:

- **Two callers, one contract.** A human gets a Spec Card through LangGraph `interrupt()`. An LLM or MCP client gets a structured `ClarificationRequired` reply immediately and cannot approve its own clarification.
- **Two independent defences.** A `sqlglot` AST allowlist runs first. Execution then happens on a DuckDB connection that is read-only, has external access disabled, extensions disabled and configuration locked.
- **Bounded self-repair.** At most 3 retries, fed with the exact error. An empty result triggers a retry only when a differently spelled stored value proves a literal mismatch, so a genuinely empty answer is left alone.
- **A frozen benchmark.** 60 Olist questions with gold DuckDB SQL, scored by result set, and a cumulative ablation (`baseline -> +semantic -> +repair -> +gate`).

**Status.** The code, the 162-test deterministic suite and the evaluation harness are complete. **Live evaluation numbers are not in yet**: every cell marked `TBD` below is unmeasured, and nothing here should be quoted until it is filled from `evals/results/`.

## Repo Structure

```
data-analyst-agent/
├── pyproject.toml
├── .env.example
├── data/
│   ├── load_olist.py            # downloads pinned CSVs, builds and verifies olist.duckdb
│   └── semantic_layer.yaml      # revenue, late delivery, customers, as-of date, known traps
├── src/
│   ├── config.py                # settings + OpenAI-compatible LLM client (retry/backoff via SDK)
│   ├── db.py                    # the only way to open the database (lockdown + timeout)
│   ├── guardrail.py             # sqlglot AST validation + fetchmany row cap
│   ├── prompts.py               # schema and system prompts shared by eval and graph
│   ├── state.py                 # IntentInterpretation, ClarificationRequired, AgentState
│   ├── nodes.py                 # interpret, confirm, generate, guard, execute
│   ├── graph.py                 # LangGraph wiring, MemorySaver, ask() / resume()
│   ├── demo.py                  # demo helpers (fault injection, attack runner)
│   ├── app.py                   # single-page Streamlit demo
│   └── mcp_server.py            # 2-tool MCP stdio server
├── evals/
│   ├── build_questions.py       # source of truth for the 60 questions
│   ├── questions.json           # generated; 20 dev / 40 frozen test
│   ├── scorer.py                # result-set scorer
│   ├── run_baseline.py          # single-prompt baseline (B0 / B1)
│   └── run_ablation.py          # cumulative variants through the graph
└── tests/
    ├── test_smoke.py            # DuckDB lockdown
    ├── test_security.py         # guardrail attacks, read_text before/after
    ├── test_graph.py            # mocked-LLM graph behaviour
    ├── test_mcp.py              # both MCP tools, including a real stdio launch
    ├── test_app.py              # Streamlit flows via AppTest
    └── test_evals.py            # every gold query runs; scorer; runner
```

## Dataset

[Olist Brazilian e-commerce](https://github.com/olist/work-at-olist-data), pinned to commit `d9e49802f3e92d09ee94ab9ccc5e457f207a8959`. Nine tables are loaded into `data/olist.duckdb` and checked against known row counts before the file is accepted.

| Table | Rows |
|---|---|
| customers | 99,441 |
| orders | 99,441 |
| order_items | 112,650 |
| order_payments | 103,886 |
| order_reviews | 99,224 |
| products | 32,951 |
| sellers | 3,095 |
| geolocation | 1,000,163 |
| category_translation | 71 |

*Table 1. Row counts verified by `data/load_olist.py`. Purchases run from September 2016 to October 2018; the as-of date is fixed at 2018-08-31.*

Traps that make a plausible query wrong, all verified against the data and recorded in `data/semantic_layer.yaml`:

- Joining items to payments on `order_id` inflates payments from 15.8M to 20.3M (+28%).
- `payment_value` is not per installment; multiplying by `payment_installments` inflates totals about 4x.
- `customer_id` is one per order (99,441); people are `customer_unique_id` (96,096).
- Comparing delivery timestamps gives 7,827 late orders; comparing dates gives 6,535 (6,534 for delivered orders, the locked definition).
- 775 orders have no items, 547 have several reviews, 610 products have no category.

## Architecture

```
question + caller_type ("human" | "llm")
│
├── 1. interpret   deterministic rules + LLM -> IntentInterpretation        (gate variant only)
├── 2. confirm     ambiguous?
│      ├── human   LangGraph interrupt() -> Spec Card -> approve / choose / edit / cancel
│      └── llm     return ClarificationRequired at once (no blocking, no self-approval)
├── 3. generate    LLM writes one DuckDB SELECT  <──────────────────────────┐
├── 4. guard       sqlglot AST allowlist; DuckDB's own parser must agree     │ repair edge,
└── 5. execute     locked read-only DuckDB, fetchmany(500) ──────────────────┘ retries <= 3
                   (repair on syntax / runtime error, or a proven literal mismatch)
```

*Figure 1. The five-node pipeline. Policy violations (anything the guardrail rejects for safety reasons) are never retried.*

| Contract | Behaviour |
|---|---|
| `caller_type="human"` | Pauses on `interrupt()`; resumes with `approve`, `choose`, `edit` or `cancel` |
| `caller_type="llm"` | Never blocks; ambiguous input returns `ClarificationRequired` with choices |
| Row cap | `cursor.fetchmany(500)`; the SQL is never rewritten with `LIMIT` |
| Persistence | LangGraph `MemorySaver` (in-process; threads are lost on restart) |
| Success payload | `sql`, plain-English `explanation`, `rows`, `warnings`, trace (retries, attempts, tokens, latency) |

*Table 2. Dual-caller contract.*

## Evaluation Design

- **Benchmark.** 60 questions, 20 dev and 40 frozen test, stratified over 7 buckets: clear single-table (10), clear joins and windows (12), grain and fan-out (10), ambiguous (14), looks-ambiguous-but-defined (6), truly empty (4), literal mismatch (4).
- **Scoring.** Result sets are compared, not SQL text. Column names and column order are ignored, floats use a small tolerance, and row order counts only when the question asks for an order. Ambiguous items are scored against one declared default reading; other acceptable readings are recorded separately.
- **Variants.** Each adds one component to the previous: `baseline` (schema only), `semantic` (+ business definitions), `repair` (+ bounded repair loop), `gate` (+ intent gate).
- **Metrics.** `accuracy_clear`: correct answers on the non-ambiguous questions in the split (31 of the 40 test questions), the same items in every variant. `task_success`: for ambiguous questions, asking counts as success; for the rest, a correct answer. `silent_wrong`: the query ran but matched no accepted reading. Gate precision and recall treat the ambiguous questions (9 in the test split) as positives. `unnecessary_interrupt_rate`: interrupts on non-ambiguous questions divided by all non-ambiguous questions.

## Results

Model: `TBD`. Split: frozen test (n = 40). Intervals are 95% Wilson.

### Ablation

| Variant | accuracy_clear | task_success | silent_wrong | p95 latency (s) | tokens / query |
|---|---|---|---|---|---|
| baseline | TBD — pending live eval | TBD — pending live eval | TBD — pending live eval | TBD — pending live eval | TBD — pending live eval |
| + semantic | TBD — pending live eval | TBD — pending live eval | TBD — pending live eval | TBD — pending live eval | TBD — pending live eval |
| + repair | TBD — pending live eval | TBD — pending live eval | TBD — pending live eval | TBD — pending live eval | TBD — pending live eval |
| + gate | TBD — pending live eval | TBD — pending live eval | TBD — pending live eval | TBD — pending live eval | TBD — pending live eval |

*Table 3. Cumulative ablation. Compare variants question by question; with n = 40 an interval is roughly plus or minus 12 points, so small gaps are not evidence.*

### Intent gate

| Precision | Recall | Unnecessary-interrupt rate | Ambiguous n | Clear n |
|---|---|---|---|---|
| TBD — pending live eval | TBD — pending live eval | TBD — pending live eval | TBD — pending live eval | TBD — pending live eval |

*Table 4. Gate quality on the test split, from `evals/run_ablation.py --variant gate --split test`.*

### Security

These numbers are deterministic and come from the test suite, not a live model.

| Layer | Test | Attempted | Escaped |
|---|---|---|---|
| 1. `sqlglot` AST guardrail | `test_security.py::test_attack_rejected` | 35 | 0 |
| 2. DuckDB lockdown, guardrail bypassed | `test_smoke.py::test_blocked` | 13 | 0 |
| Legitimate queries wrongly blocked | `test_legitimate_allowed`, `test_every_gold_query_is_allowed` | 87 | 0 blocked |

*Table 5. The 35 layer-1 cases cover DDL/DML, `ATTACH`, `COPY`, `EXPORT`, multi-statement payloads, comment-hidden mutations, `read_*` functions, replacement scans and introspection. "Escaped" counts only this hand-written set; it is not a fuzzing result.*

| `read_text()` on a temp file | Result |
|---|---|
| Before: plain `read_only=True` connection | File contents returned |
| After, layer 1: guardrail | Rejected with `GuardrailError` |
| After, layer 2: locked connection, guardrail bypassed | Rejected with `PermissionException` |

*Table 6. Why read-only alone is not enough: a read-only DuckDB connection still reads arbitrary files unless `enable_external_access` is off.*

### Key Takeaways

TBD — pending live eval.

### Failed Experiments

TBD — pending live eval.

### Limitations

- **The test set is not blind.** The questions, the semantic layer, the gold SQL and the gate rules were all written by the project author. Replace some test questions with independently written ones before quoting gate precision or recall.
- **Small n.** 40 test questions give wide intervals, and the gate metrics rest on 9 ambiguous test items.
- **One database.** Olist only; there is no transfer check on another schema.
- **Self-reported gate confidence is not calibrated.** The deterministic rules are the reliable part of the gate; the model's `confidence` is a weak backstop.
- **Timeout is best-effort.** `Connection.interrupt()` takes effect at DuckDB internal checkpoints, not as a process kill. Memory and temp-file limits are set separately.
- **Repair is deliberately narrow.** Literal-mismatch detection covers `=` and `IN` on text columns. Other wrong-but-plausible answers are not retried.
- **The full schema goes in every prompt.** Nine tables fit, so there is no table pruning; a larger schema would need it.
- **Threads live in memory.** `MemorySaver` loses paused threads on restart, and MCP clients re-ask rather than resume.

## Usage

**Streamlit demo.** One page with a free-text box and three one-click demos:

1. *Ambiguous question* shows the Spec Card with Approve, one button per interpretation, and Cancel.
2. *Blocked attack* sends `read_text` and `DROP TABLE` straight to each defence layer, with no LLM involved.
3. *Repaired query* injects a faulty first draft (a wrong-case literal) and shows the real model repairing it on retry. The injection is labelled in the UI.

**MCP server.** Exactly two tools, both over stdio:

| Tool | Returns |
|---|---|
| `inspect_database_schema()` | Compact table schema and the locked semantic-layer definitions |
| `query_sql_agent(question, thread_id=None)` | `sql`, explanation, rows and trace, or `clarification_required` with choices |

*Table 7. MCP tools. There is no approval parameter, so a calling model cannot self-approve.*

Client configuration (replace the path):

```json
{"mcpServers": {"olist-sql": {"command": "uv", "args": ["--directory", "/path/to/data-analyst-agent", "run", "python", "src/mcp_server.py"]}}}
```

## Reproducibility

- CSVs are pinned to one upstream commit; Python packages are pinned in `pyproject.toml` and `uv.lock`.
- Every eval report records hashes of the questions file and the prompts.
- The test split saves pass/fail only, without generated SQL, so it cannot be tuned against by reading it.
- Re-running the 162 deterministic tests needs no API key.

## Requirements

Python 3.11+, [uv](https://docs.astral.sh/uv/), and for live runs any OpenAI-compatible endpoint. Key packages: `duckdb`, `sqlglot`, `langgraph`, `pydantic`, `mcp`, `streamlit`.

## How to Run

In the VS Code integrated terminal, with the project folder open:

```bash
uv sync                                        # install pinned dependencies
uv run python data/load_olist.py               # download, build and verify data/olist.duckdb
uv run pytest -q                               # deterministic tests, no API key needed

cp .env.example .env                           # then fill LLM_BASE_URL, LLM_API_KEY, LLM_MODEL
uv run streamlit run src/app.py                # demo
uv run mcp dev src/mcp_server.py               # MCP Inspector

# live evaluation: dev first, then the frozen test split once
for v in baseline semantic repair gate; do uv run python -m evals.run_ablation --variant $v; done
for v in baseline semantic repair gate; do uv run python -m evals.run_ablation --variant $v --split test; done
```

Reports are written to `evals/results/`.

## License

TBD.

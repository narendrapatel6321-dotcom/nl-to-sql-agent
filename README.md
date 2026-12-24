# NL-to-SQL Agent

A reusable, dataset-agnostic, read-only NL-to-SQL pipeline built with a 5-node LangGraph workflow. It checks ambiguity before writing SQL, enforces two independent read-only safety layers, and retries on SQL errors or literal mismatches. The Olist e-commerce dataset is used only to validate and benchmark the setup; nothing in `src/` is hardcoded to it. This repository is v1 (pure NL-to-SQL) of a broader three-repo plan: this repo handles read-only SQL, a separate repo handles sandboxed Python and Pandas analysis, and a third orchestrator repo wires both in as tools.

![Architecture](architecture.svg)

## Contents

- [Why Single-Shot Fails](#why-single-shot-fails)
- [How It Works (5-Node Pipeline)](#how-it-works-5-node-pipeline)
- [Two Layers of Safety](#two-layers-of-safety)
- [Evaluation Results](#evaluation-results)
- [Cross-Dataset Proof (TPC-H)](#cross-dataset-proof-tpc-h)
- [Swapping in a New Dataset](#swapping-in-a-new-dataset)
- [Quickstart](#quickstart)
- [Tech Stack](#tech-stack)
- [Repository Layout](#repository-layout)

## Why Single-Shot Fails

Single-shot LLM-to-SQL demos often fail silently on real data in three ways:

1. **Wrong totals from joins:** Joining one-to-many tables (such as order items, payments, and reviews) before grouping silently inflates sums and counts.
2. **Quiet guessing:** Words like "sales" or "best sellers" mean different things to different people; a basic prompt picks one meaning and never tells you.
3. **Simple spelling mismatches:** Filtering on `'São Paulo'` or `'Credit Card'` returns zero rows with no SQL error when the database stores `'sao paulo'` or `'credit_card'`.

This project fixes those three problems with a step-by-step pipeline.

## How It Works (5-Node Pipeline)

Implemented in `src/graph.py`, `src/nodes.py`, and `src/state.py`.

1. **`interpret` (intent and ambiguity check):** Inspects the question against the schema and optional semantic definitions to flag missing metrics, time ranges, or thresholds.
2. **`confirm` (dual-caller gate):** Separated from `interpret` so resuming a paused run does not re-call the LLM.
   - `caller_type="human"`: Pauses via LangGraph `interrupt()` and shows an "In my own words" Spec Card with options to approve, choose, edit, or cancel before any SQL runs.
   - `caller_type="llm"`: Never blocks on UI input; returns a structured `ClarificationRequired` payload so calling agents or MCP clients can handle it.
3. **`generate` (write DuckDB SQL):** Builds a read-only DuckDB query using the table schema and optional semantic YAML.
4. **`guard` (SQL safety check):** Parses the query with `sqlglot` and checks agreement with DuckDB's `extract_statements()`. Rejects anything that is not a single read-only `SELECT` or `WITH` statement. Policy violations are never retried.
5. **`execute` (run and repair):** Executes the query on a locked-down read-only DuckDB connection (capped at 500 rows). If it hits a SQL error or an empty-result literal mismatch, it feeds the exact error back to `generate` and retries up to 3 times.

## Two Layers of Safety

### Layer 1: SQL AST Check (`src/guardrail.py`)

- Allows only a single `SELECT` or `WITH` statement.
- Blocks DDL, DML, `ATTACH`, `COPY`, `EXPORT`, `PRAGMA`, and file-reading or environment functions (such as `read_text`).
- Restricts queries to a dynamic table allowlist queried directly from the active database catalog (`list_tables()`).
- Requires parser agreement between `sqlglot` and DuckDB's `extract_statements()`.

### Layer 2: DuckDB Engine Lockdown (`src/db.py`)

- Opens DuckDB with `read_only=True`.
- Disables external file access (`enable_external_access=false`) and extensions (`autoload_known_extensions=false`, `autoinstall_known_extensions=false`, `allow_community_extensions=false`).
- Applies memory, thread, and isolated temporary directory limits, plus a best-effort timer interrupt.
- Applies `lock_configuration=true` last.
- Enforces the 500-row cap in Python via `fetchmany(500)` rather than mutating SQL strings.

### Zero-LLM Attack Verification (`demo.run_attacks()`)

Both attack queries are blocked independently by Layer 1 and Layer 2:

```sql
SELECT content FROM read_text('.env');
DROP TABLE some_table;
```

## Evaluation Results

Four variants were tested sequentially on the same frozen Olist test split (N = 40 questions, 7 buckets), with `api_errors: 0` on all four runs. Model used: `gemini-3.5-flash-lite`, paced at 7.5 seconds between questions to stay under a 15 RPM free-tier limit.

| Variant | What it adds |
|---|---|
| `baseline` | Table schema only, one shot |
| `semantic` | Business definitions and data notes (`data/semantic_layer.yaml`) |
| `repair` | Bounded retry loop (up to 3 tries) for SQL errors and spelling mismatches |
| `gate` | Upfront ambiguity check |

### Ablation Results

| Metric | `baseline` | `semantic` | `repair` | **`gate`** |
|---|---|---|---|---|
| Clear Accuracy (n=31) | 58.1% (18/31) | 93.5% (29/31) | 93.5% (29/31) | **93.5% (29/31)** |
| Clear Accuracy, 95% Wilson CI | [40.8%, 73.6%] | [79.3%, 98.2%] | [79.3%, 98.2%] | **[79.3%, 98.2%]** |
| Task Success (n=40) | 45.0% (18/40) | 72.5% (29/40) | 72.5% (29/40) | **85.0% (34/40)** |
| Task Success, 95% Wilson CI | [30.7%, 60.2%] | [57.2%, 83.9%] | [57.2%, 83.9%] | **[70.9%, 92.9%]** |
| Silent Wrong Rate | 35.0% | 7.5% | 10.0% | **5.0%** |
| Exec Error Rate | 2.5% | 0.0% | 0.0% | **0.0%** |
| Gate Precision / Recall | N/A | N/A | N/A | **1.00 / 0.56** |
| Mean Retries | 0.00 | 0.00 | 0.00 | **0.00** |
| Median / p95 Latency | 1.20s / 3.82s | 0.97s / 4.78s | 2.68s / 5.25s | **3.92s / 9.81s** |
| Mean Tokens | 533 | 1,077 | 1,078 | **2,478** |

> `gate` has the highest task success and lowest silent wrong rate, at a higher token and latency cost. It caught 5/9 ambiguous prompts with 0 false positives (0.0% unnecessary interrupt rate).

### Per-Bucket Task Success

| Bucket | `baseline` | `semantic` | `repair` | `gate` |
|---|---|---|---|---|
| `clear_single` | 7/7 | 7/7 | 7/7 | 7/7 |
| `clear_join` | 1/8 | 6/8 | 6/8 | 6/8 |
| `grain` | 6/7 | 7/7 | 7/7 | 7/7 |
| `ambiguous` | 0/9 | 0/9 | 0/9 | 5/9 |
| `looks_ambiguous` | 0/4 | 4/4 | 4/4 | 4/4 |
| `empty` | 3/3 | 3/3 | 3/3 | 3/3 |
| `literal` | 1/2 | 2/2 | 2/2 | 2/2 |

### Key Takeaways

- **The semantic layer drove the biggest improvement.** Clear accuracy jumped +35.4 points (58.1% to 93.5%), silent wrong answers fell from 35.0% to 7.5%, and execution errors dropped to 0.0%. Most of that lift came from `clear_join` (1/8 to 6/8) and `looks_ambiguous` (0/4 to 4/4).
- **The repair loop stayed idle on the test split** (`mean_retries: 0.00`) because `semantic` already hit 0.0% execution errors and 2/2 on `literal`. The slight silent-wrong shift from 7.5% to 10.0% between `semantic` and `repair` is normal LLM sampling variance. In the fault-injection demo (`'Delivered'` instead of `'delivered'`), the repair loop caught the empty result and fixed it in 1 retry.
- **The intent gate traded speed and tokens for safety.** It caught 5/9 ambiguous prompts with 0 false positives, lifting overall task success from 72.5% to 85.0% and cutting silent wrong answers to 5.0%, at roughly 2.3x mean tokens (2,478 vs 1,077) and about 4x median latency (3.92s vs 0.97s; p95 9.81s).

### Honest Limits

- Olist has only 9 clean tables, so this benchmark does not test schema linking inside a 50-table warehouse.
- The test split has 40 questions (and smaller counts per bucket), so a single flipped answer moves a bucket score noticeably and Wilson 95% confidence intervals are wide.
- Free-tier API rate limits require pacing requests (7.5 seconds apart for a 15 RPM cap) to finish cleanly without 429 errors.

## Cross-Dataset Proof (TPC-H)

To verify nothing in `src/` depends on Olist, the notebook generates a real TPC-H database (8 tables, scale factor 0.01) using DuckDB's built-in generator and runs the exact same pipeline with no semantic YAML and no code changes.

- The guardrail dynamically switched its allowed table list to the 8 TPC-H tables (`customer`, `lineitem`, `nation`, `orders`, `part`, `partsupp`, `region`, `supplier`) and blocked an Olist-only table (`order_items`).
- Across 8 varied test prompts (single aggregation, top-5 join, regional revenue sum, date filter, `HAVING`/`GROUP BY`, segment average, window rank, and one ambiguous prompt), all 7 clear queries returned status `ok` with 0 retries, and the ambiguous prompt ("Show the best suppliers.") returned `clarification_required`.

## Swapping in a New Dataset

To run this agent on another DuckDB dataset, provide:

| Input | Required | How to pass it |
|---|---|---|
| DuckDB database file path | Yes | `--db` in evals, or `db_path` in `build_graph()` |
| Semantic definitions YAML | No (pass `None` for schema-only mode) | `--semantic` in evals, or `semantic_path` in `build_graph()` |
| Evaluation questions JSON | No | `--questions` in evals |

## Quickstart

### Google Colab (recommended for the notebook)

Google Colab (Ubuntu Linux) is the recommended runner for `nl-to-sql-agent.ipynb` and avoids native cryptography/OpenSSL build issues on Intel Macs. Store `LLM_API_KEY` in Colab Secrets.

Run `uv sync --frozen` to populate `.venv`, then add `.venv/lib/python*/site-packages` to `sys.path` before importing `src` in Python notebook cells (or use `uv run` for shell commands).

### Local Linux with `uv`

1. Install dependencies from the lockfile:

```bash
uv sync --frozen
```

2. Build the reference Olist DuckDB database (pinned CSV commit, locked definitions: revenue 13,221,498.11, late orders 6,534):

```bash
uv run python data/load_olist.py
```

3. Run offline tests:

```bash
uv run pytest -q
```

4. Configure environment variables (copy `.env.example` to `.env`):

```bash
cp .env.example .env
```

`LLM_BASE_URL` is an OpenAI-compatible endpoint. Example values:

```text
LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
LLM_API_KEY=
LLM_MODEL=gemini-3.5-flash-lite
```

5. Run the 4-step ablation. Run dev first before `--split test`, and use `--delay` to pace free-tier RPM limits:

```bash
uv run python -m evals.run_ablation --variant baseline --split test --delay 7.5
uv run python -m evals.run_ablation --variant semantic --split test --delay 7.5
uv run python -m evals.run_ablation --variant repair --split test --delay 7.5
uv run python -m evals.run_ablation --variant gate --split test --delay 7.5
```

6. Optional interfaces:

```bash
# Streamlit UI
uv run streamlit run src/app.py

# MCP stdio server (2 tools: inspect_database_schema, query_data_analyst)
uv run mcp dev src/mcp_server.py
```

## Tech Stack

Python 3.11+, `uv`, LangGraph, DuckDB, `sqlglot`, Pydantic v2, `pydantic-settings`, OpenAI-compatible client SDK, PyYAML, Streamlit, official `mcp` Python SDK, `pytest`.

## Repository Layout

| Path | Purpose |
|---|---|
| `src/config.py` | Settings and OpenAI-compatible LLM client wrapper |
| `src/db.py` | Locked-down read-only DuckDB connection, catalog listing, and timeout handling |
| `src/guardrail.py` | `sqlglot` AST allowlist, forbidden function/node checks, and DuckDB parser agreement |
| `src/prompts.py` | System and node prompts with optional semantic YAML injection |
| `src/state.py` | LangGraph `AgentState` schema |
| `src/nodes.py` | Five pipeline nodes (`interpret`, `confirm`, `generate`, `guard`, `execute`) and variant configs |
| `src/graph.py` | Compiled LangGraph `StateGraph` with `ask()` and `resume()` helpers |
| `src/demo.py` | Zero-LLM attack runner, fault-injection LLM wrapper, and demo fixtures |
| `src/app.py` | Streamlit UI |
| `src/mcp_server.py` | Thin stdio MCP wrapper exposing `caller_type="llm"` tools |
| `data/load_olist.py` | Downloads pinned Olist CSVs, verifies row counts and data traps, and builds `data/olist.duckdb` |
| `data/semantic_layer.yaml` | Business metric definitions, as-of date rules, and data notes for Olist |
| `evals/questions.json` | Stratified 60-question Olist evaluation set (20 dev / 40 frozen test) |
| `evals/scorer.py` | Frozen result-set scorer and Wilson 95% confidence interval calculation |
| `evals/run_baseline.py` | Single-prompt baseline runner |
| `evals/run_ablation.py` | Paced ablation runner supporting `--variant`, `--split`, `--semantic`, `--db`, `--questions`, and `--delay` |
| `tests/` | Unit, graph, security, MCP, app, and eval tests |
| `docs/architecture.svg` | 5-node pipeline diagram |
| `pyproject.toml`, `uv.lock` | Project metadata and locked dependencies |

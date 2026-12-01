# data-eng-agent-team

> [🇧🇷 Português](README.md) · 🇺🇸 English

An AI agent team for **data engineering** where **every piece of work is reviewed by a model from a different provider** before it is accepted, like a code review. Runs on any PC: `git clone`, put your keys in `.env`, run one command.

- **LangGraph** drives the flow (lead → specialist → deterministic checks → reviewer → rework → human approval).
- **LiteLLM** gives you Anthropic, OpenAI, Gemini, OpenRouter and Ollama (local); switch models in `agents.yaml` or `.env`.
- **Cross-provider review is enforced**: the app **refuses to start** if an agent's reviewer is from the same provider family as its author (`openrouter/anthropic/...` counts as Anthropic).
- **Second quality gate**: **Gemini Decision 1** (free on the Gemini free tier) answers yes/no questions after the reviewer approves. **Jev (TypeSafe)** stays optional.
- **Cost log**: every model and gate call goes to `workspace/runs/costs.jsonl`.

## Flow

```mermaid
flowchart TD
  U[You: CLI or Web] --> L[Lead: splits the request]
  L --> N{Next assignment}
  N --> A[Specialist author]
  A --> C[Deterministic checks: Python/SQL/YAML syntax, secrets, destructive ops]
  C -- fail --> RW[Rework with feedback]
  C -- ok --> R[Reviewer on ANOTHER provider + Gemini Decision 1 / Jev]
  R -- request changes --> RW
  RW -- up to 2x --> A
  RW -. budget exhausted .-> X[Rejected, nothing written]
  R -- approve --> H{Destructive?}
  H -- yes --> HA[Human approval]
  H -- no --> AP[Write to workspace + commit on agents/RUN_ID]
  HA -- yes --> AP
  HA -- no --> D[Declined]
  AP --> N
  X --> N
  D --> N
  N -- done --> F[Report]
```

## Default team (author → reviewer)

| Agent | Role | Author | Reviewer |
|---|---|---|---|
| lead | plans and routes | `anthropic/claude-sonnet-5-5` | — |
| etl | Python ingestion/ETL | `openai/gpt-6.2-sol` | `anthropic/claude-opus-5-5` |
| sql_dbt | SQL and dbt models | `openai/gpt-6.2-sol` | `anthropic/claude-opus-5-5` |
| data_quality | data tests and quality | `gemini/gemini-4-hydrogen` | `anthropic/claude-opus-5-5` |
| orchestration | Airflow DAGs / Dagster assets | `gemini/gemini-4-hydrogen` | `anthropic/claude-opus-5-5` |
| cloud_infra | Terraform, Docker, cloud | `anthropic/claude-sonnet-5-5` | `openai/gpt-6.2-sol` |
| docs | READMEs, data dictionaries, runbooks | `gemini/gemini-4-hydrogen` | `anthropic/claude-sonnet-5-5` |

Why Claude reviews most work: in [arXiv 2607.21656](https://arxiv.org/html/2607.21656), Claude reviewing GPT drafts raised the pass rate from 71.6% to 89.7%, while GPT reviewing Claude drafts dropped it from 91.4% to 82.8%. Small study (116 tasks): measure on your own work. Every model is overridable by env var (e.g. `ETL_MODEL=openrouter/deepseek/deepseek-v4-pro`).

Gemini writers start with the newest model that has a free tier, `gemini-4-hydrogen`. If it fails (429/503/timeout), the team moves immediately to `gemini-3.8-flash`, and if that fails too, to **Claude `claude-haiku-5-5`** (`GEMINI_FALLBACKS`). There is no flash-lite fallback. Do not use argon/neon/carbon: no free tier.

**Review stays cross-vendor even after a fallback:** if Claude ended up writing the work and the configured reviewer is also Claude, the reviewer switches to `gemini-4-hydrogen` (which falls back to `gemini-3.8-flash`). If both Gemini models fail, the review is **skipped** (never a same-manufacturer review), the reason is logged, and only the Decision 1 gate can approve. With no reviewer and no gate, the work is not accepted.

`GEMINI_FREE_TIER=1` (key without billing): Gemini calls count as US$0 in the log and spend cap, and the list price is kept in `list_cost_usd`. Pro models need billing. Project rule: even among cheap models, always use the **newest** one from each vendor; On Claude the cheap fallback is `claude-haiku-5-5` (`ANTHROPIC_FALLBACKS`).

**Gate fallback (never silently disappears):** Decision 1 runs first. If it fails (timeout, 5xx, 429, auth or unparseable reply), the team tries Jev (if `TYPESAFE_API_KEY` is set) and then Claude `claude-haiku-5-5` (`GATE_FALLBACK_MODEL`) with the SAME questions, a JSON-only answer (`{id: {"p": 0-1}}`) and the same `GATE_MIN_PASS`. That call is logged as `gate=claude_fallback` with real tokens and cost and `calibrated=false` (an LLM's stated probability is not calibrated like a decision model's). If the writer also ended up on Claude, the gate still runs, marked `independent=false`. A failed gate is never a pass: if every gate fails, the work goes back for rework. Failed attempts are kept in `costs.jsonl` at US$0 with the error.

**Spend cap:** `DE_TEAM_BUDGET_USD` (`.env.example` default: 1.00). Before every call the team projects the worst case (prompt + max output tokens) and stops if the total would exceed the cap. The result says `stopped: budget`.

**Only Gemini + Anthropic keys (no OpenAI)?** Use `config/agents.gemini-claude.yaml`: every writer is Gemini (newest first) and every reviewer is Claude.

```bash
DE_TEAM_CONFIG=config/agents.gemini-claude.yaml uv run de-team run "task"
```

## Quickstart

```bash
git clone https://github.com/michael-eng-ai/data-eng-agent-team.git
cd data-eng-agent-team
cp .env.example .env          # add your keys
docker compose up --build     # http://localhost:8000
# or without Docker:
uv sync                       # add --extra dbt for dbt-core + dbt-duckdb
uv run de-team check-config
uv run de-team run "build a dbt model with revenue per customer from raw.orders"
uv run de-team web
# no keys at all (demo):
uv run de-team run --mock "daily Airflow DAG"
```

## Commands

| Command | What it does |
|---|---|
| `de-team check-config` | validates `agents.yaml`, the cross-provider rule and API keys |
| `de-team run "task"` | runs the team; asks before applying destructive changes (`--yes` auto-approves, `--json` prints JSON) |
| `de-team sql "select ..."` | read-only query on the workspace DuckDB |
| `de-team web` | minimal web UI |

## Tools and safety

- **Read-only SQL**: sqlglot allows only SELECT/DESCRIBE, and DuckDB is opened `read_only`.
- **dbt**: `parse`, `compile`, `ls` and `docs` are free. `run`, `build`, `seed`, `snapshot` and `test` require approval.
- **Python sandbox**: subprocess with timeout, CPU/memory/file limits and **no API keys in its env**. Real isolation is the container (non-root).
- **Files**: agents can write only inside `workspace/`. Absolute paths, `..` and `.git` are blocked.
- **Git**: commits only to `agents/<run_id>` branches, never `main`, and never pushed.
- **Destructive operations** (DROP/DELETE/TRUNCATE, `terraform apply`, `dbt run`...): need human approval. Proposed commands are **never executed**; they go to a `RUNBOOK_*.md` for you to run.
- **Secrets**: hard-coded keys in generated code fail the checks. `.env` is git-ignored.
- The web UI has no login: compose binds it to `127.0.0.1` only.

## Second quality gate (Gemini Decision 1 / Jev)

After the cross-provider reviewer approves, a decision model answers typed questions about the work, each with a probability from 0 to 1:

- `completes_task`: does the work complete the task?
- `safe_to_apply`: is it safe to apply (no accidental data loss, no hard-coded secrets)?
- `schema_ok`: do the tables and columns it uses exist in the warehouse schema?
- `no_destructive_unapproved`: does no destructive operation run without human approval?

Anything below `GATE_MIN_PASS` (default 0.7; `JEV_MIN_PASS` also works) goes back for rework.

| `QUALITY_GATE` | Behaviour |
|---|---|
| `auto` (default) | Gemini Decision 1 if `GEMINI_API_KEY` is set; else Jev if `TYPESAFE_API_KEY`; else none |
| `gemini_decision` | Gemini Decision 1 only |
| `jev` | Jev only |
| `both` | both must pass |
| `none` | off |

- **Gemini Decision 1**: `POST https://generativelanguage.googleapis.com/v1beta/decisions` (beta API), model `gemini-decision-1`, with the key in the `x-goog-api-key` header so it never appears in URLs or logs. The free tier is free of charge, but Google may use free-tier data to improve its products. The paid tier is US$0.10 per 1M input tokens, and output is always 0 tokens. Set `GEMINI_DECISION_PRICE_PER_M=0.10` on the paid tier.
- **Jev (TypeSafe)**: optional, `POST https://api.typesafe.ai/v1/systemone` with `noul` questions.
- Decision models **cannot write or extract text**: they only decide. If the gate API fails, the reviewer's approval stands and the error is logged.
- **Future, not implemented**: models like Liquid d1.2 / d1.2-ultra can *read* values out of text (with spans), which Decision 1 cannot. They could be added as an extractor.

## Cost

Every call (writers, reviewers, lead and gate) is written to `workspace/runs/costs.jsonl` with model, tokens and an estimated cost from LiteLLM's list prices. On the free tier the real cost is zero. Decision 1 cost uses `GEMINI_DECISION_PRICE_PER_M`. `de-team run` prints the total at the end.

Tiny real smoke test (spends a few tokens, uses only the keys you have, never prints keys):

```bash
uv run python scripts/smoke.py
```

## Configuration

- `config/agents.yaml`: roles, models and `max_rework` (default 2). `${VAR:-default}` reads `.env`.
- Ollama: `model: ollama/llama3.1` plus `OLLAMA_BASE_URL` (in Docker: `http://host.docker.internal:11434`).
- Only one provider? The check fails on purpose. OpenRouter gives you another vendor with a single key (e.g. reviewer `openrouter/deepseek/deepseek-v4-pro`).

## Tests

```bash
uv run pytest -q             # mocked LLMs, no tokens spent
uv run ruff check src tests
```

## Honest limits

- Cross-model review is a useful signal, not proof. Tests and deterministic checks matter more.
- Specialists produce files; they do not get a free-form tool loop (on purpose, for safety).
- Default model ids exist in LiteLLM's catalog as of Dec 2026 but change fast: override them in `.env`.
- Parameters a model does not accept (e.g. `temperature` on Gemini 3.5 and Claude 5.5) are dropped automatically.

MIT license.

## CI

The GitHub Actions workflow lives in `ci/github-actions-ci.yml` (tests on Python 3.11–3.13, ruff, CLI smoke test, Docker build). To enable it: `mkdir -p .github/workflows && git mv ci/github-actions-ci.yml .github/workflows/ci.yml && git commit -m "ci: enable" && git push`. It was not enabled at creation because the token used lacked the `workflow` scope.

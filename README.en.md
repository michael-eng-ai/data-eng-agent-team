# data-eng-agent-team

> [🇧🇷 Português](README.md) · 🇺🇸 English

An AI agent team for **data engineering** where **every piece of work is reviewed by a model from a different provider** before it is accepted, like a code review. Runs on any PC: `git clone`, put your keys in `.env`, run one command.

- **LangGraph** drives the flow (lead → specialist → deterministic checks → reviewer → rework → human approval).
- **LiteLLM** gives you Anthropic, OpenAI, Gemini, OpenRouter and Ollama (local); switch models in `agents.yaml` or `.env`.
- **Cross-provider review is enforced**: the app **refuses to start** if an agent's reviewer is from the same provider family as its author (`openrouter/anthropic/...` counts as Anthropic).
- **Jev (TypeSafe)** is an optional second quality gate, enabled only when `TYPESAFE_API_KEY` is set.

## Flow

```mermaid
flowchart TD
  U[You: CLI or Web] --> L[Lead: splits the request]
  L --> N{Next assignment}
  N --> A[Specialist author]
  A --> C[Deterministic checks: Python/SQL/YAML syntax, secrets, destructive ops]
  C -- fail --> RW[Rework with feedback]
  C -- ok --> R[Reviewer on ANOTHER provider + optional Jev]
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
| data_quality | data tests and quality | `gemini/gemini-pro-latest` | `anthropic/claude-opus-5-5` |
| orchestration | Airflow DAGs / Dagster assets | `gemini/gemini-pro-latest` | `anthropic/claude-opus-5-5` |
| cloud_infra | Terraform, Docker, cloud | `anthropic/claude-sonnet-5-5` | `openai/gpt-6.2-sol` |
| docs | READMEs, data dictionaries, runbooks | `gemini/gemini-pro-latest` | `anthropic/claude-sonnet-5-5` |

Why Claude reviews most work: in [arXiv 2607.21656](https://arxiv.org/html/2607.21656), Claude reviewing GPT drafts raised the pass rate from 71.6% to 89.7%, while GPT reviewing Claude drafts dropped it from 91.4% to 82.8%. Small study (116 tasks): measure on your own work. Every model is overridable by env var (e.g. `ETL_MODEL=openrouter/deepseek/deepseek-v4-pro`).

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

## Jev (optional)

With `TYPESAFE_API_KEY` set, after the reviewer approves, Jev answers two yes/no (`noul`) questions: `completes_task` and `safe_to_apply`. Anything below `JEV_MIN_PASS` (default 0.7) goes back for rework. The integration follows the official docs (`POST https://api.typesafe.ai/v1/systemone`). Jev decides; it does not write or plan. If its API fails, the reviewer's approval stands and the error is logged.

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
- Default model ids exist in LiteLLM's catalog as of Nov 2026 but change fast: override them in `.env`.

MIT license.

## CI

The GitHub Actions workflow lives in `ci/github-actions-ci.yml` (tests on Python 3.11–3.13, ruff, CLI smoke test, Docker build). To enable it: `mkdir -p .github/workflows && git mv ci/github-actions-ci.yml .github/workflows/ci.yml && git commit -m "ci: enable" && git push`. It was not enabled at creation because the token used lacked the `workflow` scope.

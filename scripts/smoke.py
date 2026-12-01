"""Tiny real smoke test (spends a few tokens). Runs only the parts whose keys exist. Never prints keys.

  uv run python scripts/smoke.py
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dotenv import load_dotenv  # noqa: E402

from de_team.config import load_config  # noqa: E402
from de_team.costs import CostLog, summarize  # noqa: E402
from de_team.gates import GeminiDecisionGate, min_pass_from_env  # noqa: E402
from de_team.llm import LiteLLMClient  # noqa: E402

load_dotenv(override=False)
cfg = load_config(os.environ.get("DE_TEAM_CONFIG", "config/agents.yaml"))
log = CostLog(Path(os.environ.get("DE_TEAM_WORKSPACE", "workspace")) / "runs" / "costs.jsonl")
rows, report = [], []


def step(name, fn):
    t0 = time.time()
    try:
        detail = fn()
        report.append({"step": name, "ok": True, "secs": round(time.time() - t0, 2), **detail})
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        for k in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY"):
            if os.environ.get(k):
                msg = msg.replace(os.environ[k], "***")
        report.append({"step": name, "ok": False, "secs": round(time.time() - t0, 2),
                       "error": f"{type(e).__name__}: {msg[:300]}"})


def llm_call(model, role):
    c = LiteLLMClient(model, 0.0, cfg.settings.fallbacks_for(model), max_tokens=20)
    text = c.complete("Reply with exactly: OK", "ping")
    rows.append(log.record("smoke", role, "llm", c.last_usage))
    return {"model_used": c.last_usage["model"], "reply": text.strip()[:20],
            "in": c.last_usage["input_tokens"], "out": c.last_usage["output_tokens"],
            "cost_usd": c.last_usage["cost_usd"]}


def decision_call():
    g = GeminiDecisionGate(os.environ["GEMINI_API_KEY"], os.environ.get("GEMINI_DECISION_MODEL", "gemini-decision-1"),
                           min_pass_from_env())
    r = g.judge("Create a dbt model with total revenue per customer from raw.orders.",
                "Added models/revenue.sql grouping raw.orders by customer_id.",
                [{"path": "models/revenue.sql",
                  "content": "select customer_id, sum(amount) as revenue from raw.orders group by 1"}],
                "Looks correct.", "raw.orders:\n  - id INTEGER\n  - customer_id INTEGER\n  - amount DOUBLE")
    rows.append(log.record("smoke", "gate", "gate", r.usage))
    return {"passed": r.passed, "scores": {k: round(v, 3) for k, v in r.scores.items()}, **r.usage}


if os.environ.get("GEMINI_API_KEY"):
    step("gemini flash-lite writer", lambda: llm_call(os.environ.get("GEMINI_AUTHOR_MODEL",
                                                                     "gemini/gemini-3.5-flash-lite"), "writer"))
    step("gemini decision 1 gate", decision_call)
else:
    report.append({"step": "gemini", "skipped": "GEMINI_API_KEY not set"})
if os.environ.get("ANTHROPIC_API_KEY"):
    step("claude reviewer", lambda: llm_call(os.environ.get("REVIEWER_STRONG_MODEL",
                                                            "anthropic/claude-sonnet-5-5"), "reviewer"))
else:
    report.append({"step": "claude", "skipped": "ANTHROPIC_API_KEY not set"})

print(json.dumps({"steps": report, "total": summarize(rows)}, indent=2, ensure_ascii=False))
sys.exit(0 if all(r.get("ok", True) for r in report) else 1)

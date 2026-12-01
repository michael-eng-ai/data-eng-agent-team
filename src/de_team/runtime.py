"""Wire config + providers + tools into a runnable team."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from dotenv import load_dotenv
from langgraph.types import Command

from .config import load_config
from .costs import Budget, BudgetedLLM, BudgetExceeded, CostLog, summarize
from .gates import gate_from_env
from .graph import Team, new_run
from .llm import FakeLLM, LiteLLMClient, default_fake_responder
from .tools.sql import ReadOnlySQL, create_sample_warehouse
from .tools.workspace import Workspace


def mock_enabled() -> bool:
    return os.environ.get("DE_TEAM_MOCK", "0").lower() in ("1", "true", "yes")


def build_team(config_path: str = "config/agents.yaml", mock: bool | None = None) -> tuple[Team, object]:
    load_dotenv(override=False)
    mock = mock_enabled() if mock is None else mock
    cfg = load_config(config_path, check_keys=not mock)
    ws = Workspace(os.environ.get("DE_TEAM_WORKSPACE", "workspace"))
    db = Path(os.environ.get("DE_TEAM_DUCKDB", str(ws.root / "warehouse.duckdb")))
    if not db.exists():
        create_sample_warehouse(db)
    schema = ReadOnlySQL(db).schema()
    if mock:
        def factory(model, role):
            return FakeLLM(model, role, default_fake_responder)
    else:
        cap = os.environ.get("DE_TEAM_BUDGET_USD")
        budget = Budget(float(cap) if cap else None)
        st = cfg.settings

        def factory(model, role):
            max_out = (st.max_tokens_lead if role == "lead" else
                       st.max_tokens_reviewer if role.startswith("reviewer") else st.max_tokens_author)
            if role == "gate":  # Claude fallback gate: exactly the configured model, small JSON answer
                return BudgetedLLM(LiteLLMClient(model, st.temperature, [], 1500), budget)
            writer = role != "lead" and not role.startswith("reviewer")
            chain = st.fallbacks_for(model, cross_vendor=writer)
            return BudgetedLLM(LiteLLMClient(model, st.temperature, chain, max_out), budget)
    fb_model = os.environ.get("GATE_FALLBACK_MODEL", "anthropic/claude-haiku-5-5").strip()
    fb_ok = bool(fb_model) and not mock and (not fb_model.startswith("anthropic/")
                                             or bool(os.environ.get("ANTHROPIC_API_KEY")))
    fb_llm = factory(fb_model, "gate") if fb_ok else None
    gate = gate_from_env(fb_llm) if not mock else _mock_gate()
    team = Team(cfg=cfg, llm_factory=factory, workspace=ws, schema=schema, gate=gate,
                cost_log=CostLog(ws.root / "runs" / "costs.jsonl"))
    return team, team.build()


def _mock_gate():
    from .jev import NullGate

    return NullGate()  # mock runs never call real gate APIs


def pending_interrupt(graph, config) -> dict | None:
    snap = graph.get_state(config)
    for t in getattr(snap, "tasks", ()) or ():
        for it in getattr(t, "interrupts", ()) or ():
            return it.value
    return None


def run_task(graph, task: str, approver: Callable[[dict], bool]) -> dict:
    """Run to completion, asking `approver` whenever a destructive change needs a human."""
    state, config = new_run(task)
    stopped = None
    try:
        graph.invoke(state, config)
        while (req := pending_interrupt(graph, config)) is not None:
            graph.invoke(Command(resume={"approve": bool(approver(req))}), config)
    except BudgetExceeded as e:
        stopped = f"budget: {e}"
    final = graph.get_state(config).values
    return {"run_id": final.get("run_id"), "plan": final.get("plan"), "results": final.get("results", []),
            "log": final.get("log", []), "usage": final.get("usage", []), "reviews": final.get("reviews", []),
            "cost": summarize(final.get("usage", [])), "stopped": stopped}

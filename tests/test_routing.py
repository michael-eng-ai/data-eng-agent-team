"""Writer fallback to Claude must never be reviewed by Claude."""

import json

from de_team.config import load_config, provider_family
from de_team.graph import Team
from de_team.jev import GateResult
from de_team.runtime import run_task
from de_team.tools.workspace import Workspace

GOOD = json.dumps({"summary": "s", "files": [{"path": "m.sql", "content": "select 1"}], "commands": []})
APPROVE = json.dumps({"verdict": "approve", "blocking_issues": []})


class ScriptedLLM:
    """Pretends the call was served by `served` (as after a provider fallback)."""

    def __init__(self, model, role, served=None, fail=False, calls=None):
        self.model, self.role, self.fail, self.calls = model, role, fail, calls
        self.served = served or model
        self.last_usage = None

    def complete(self, system, user):
        self.calls.append((self.role, self.model))
        if self.fail:
            raise RuntimeError("503 UNAVAILABLE")
        self.last_usage = {"model": self.served, "input_tokens": 1, "output_tokens": 1, "cost_usd": 0.0}
        if self.role == "lead":
            return json.dumps({"plan": "p", "assignments": [{"agent": "etl", "task": "t"}]})
        return APPROVE if self.role.startswith("reviewer") else GOOD


class Gate:
    enabled, name = True, "fake-decision"

    def __init__(self, ok):
        self.ok = ok

    def judge(self, *a, **k):
        return GateResult(self.ok, {"completes_task": 0.9 if self.ok else 0.1}, "ok" if self.ok else "low")


def _team(tmp_path, gemini_down, gate=None):
    cfg = load_config("config/agents.gemini-claude.yaml")
    calls = []

    def factory(model, role):
        if role == "etl":  # writer: Gemini chain exhausted, Claude Haiku 5.5 served it
            return ScriptedLLM(model, role, served="anthropic/claude-haiku-5-5", calls=calls)
        fail = gemini_down and model.startswith("gemini/")
        return ScriptedLLM(model, role, fail=fail, calls=calls)

    kw = {"gate": gate} if gate else {}
    team = Team(cfg=cfg, llm_factory=factory, workspace=Workspace(tmp_path / "ws"), git_commit=False, **kw)
    return team.build(), calls


def test_claude_written_work_is_reviewed_by_gemini(tmp_path):
    graph, calls = _team(tmp_path, gemini_down=False)
    out = run_task(graph, "x", approver=lambda r: False)
    rev = out["reviews"][0]
    assert rev["writer"] == "anthropic/claude-haiku-5-5"
    assert provider_family(rev["reviewer"]) == "gemini" and not rev["review_skipped"]
    assert not any(r.startswith("reviewer") and m.startswith("anthropic/") for r, m in calls)
    assert out["results"][0]["status"] == "accepted"


def test_review_skipped_when_no_other_vendor_gate_decides(tmp_path):
    graph, calls = _team(tmp_path, gemini_down=True, gate=Gate(True))
    out = run_task(graph, "x", approver=lambda r: False)
    rev = out["reviews"][0]
    assert rev["review_skipped"] and "anthropic" in rev["skip_reason"] and "503" in rev["skip_reason"]
    assert not any(r.startswith("reviewer") and m.startswith("anthropic/") for r, m in calls)
    assert out["results"][0]["status"] == "accepted"  # gate alone vouched
    assert any("review SKIPPED" in line for line in out["log"])


def test_review_skipped_and_no_gate_is_not_accepted(tmp_path):
    graph, _ = _team(tmp_path, gemini_down=True)
    out = run_task(graph, "x", approver=lambda r: False)
    assert out["results"][0]["status"] == "rejected"
    assert "no independent check" in out["results"][0]["reason"][0]


def test_free_tier_zeroes_gemini_cost(monkeypatch):
    import types

    from de_team.costs import Budget
    from de_team.llm import usage_from_response

    monkeypatch.setenv("GEMINI_FREE_TIER", "1")
    resp = types.SimpleNamespace(usage=types.SimpleNamespace(prompt_tokens=1000, completion_tokens=1000))
    u = usage_from_response(resp, "gemini/gemini-4-hydrogen")
    assert u["cost_usd"] == 0.0 and "list_cost_usd" in u
    assert Budget.estimate("gemini/gemini-4-hydrogen", 10000, 16000) == 0.0
    assert Budget.estimate("anthropic/claude-sonnet-5-5", 10000, 3000) > 0

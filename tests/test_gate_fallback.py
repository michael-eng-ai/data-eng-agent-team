"""Decision 1 outage -> Claude fallback gate with the same questions; a failed gate is never a pass."""

import json

import httpx
import pytest

from de_team.gates import (
    DECISION_QUESTIONS,
    ClaudeFallbackGate,
    FallbackGate,
    GeminiDecisionGate,
    gate_from_env,
)


class FakeClaude:
    def __init__(self, reply, model="anthropic/claude-haiku-5-5"):
        self.reply, self.model, self.last_usage, self.seen = reply, model, None, []

    def complete(self, system, user):
        self.seen.append(user)
        self.last_usage = {"model": self.model, "input_tokens": 100, "output_tokens": 20, "cost_usd": 0.0002}
        return self.reply


def _decision(status):
    def handler(req):
        return httpx.Response(status, json={"error": {"message": "boom"}})
    return GeminiDecisionGate("k", client=httpx.Client(transport=httpx.MockTransport(handler)))


ALL_HIGH = json.dumps({q: {"p": 0.9} for q in DECISION_QUESTIONS})


@pytest.mark.parametrize("status", [429, 500, 503, 401])
def test_decision_error_uses_claude_with_same_questions(status):
    claude = FakeClaude(ALL_HIGH)
    r = FallbackGate([_decision(status), ClaudeFallbackGate(claude, 0.7)]).judge("t", "s", [], "")
    assert r.passed and r.served_by == "claude_fallback"
    assert r.usage["gate"] == "claude_fallback" and r.usage["calibrated"] is False
    assert r.usage["cost_usd"] == 0.0002 and r.usage["input_tokens"] == 100
    assert all(q in claude.seen[0] for q in DECISION_QUESTIONS)
    assert str(status) in r.fallback_errors[0]


def test_claude_low_score_fails_with_same_threshold():
    reply = json.dumps({**{q: {"p": 0.9} for q in DECISION_QUESTIONS}, "completes_task": {"p": 0.5}})
    r = FallbackGate([_decision(503), ClaudeFallbackGate(FakeClaude(reply), 0.7)]).judge("t", "s", [], "")
    assert not r.passed and "completes_task" in r.reason


@pytest.mark.parametrize("reply", ["not json", json.dumps({"completes_task": {"p": 0.9}}),
                                   json.dumps({q: {"p": 7} for q in DECISION_QUESTIONS})])
def test_all_gates_failing_raises_never_passes(reply):
    with pytest.raises(RuntimeError, match="all quality gates failed"):
        FallbackGate([_decision(503), ClaudeFallbackGate(FakeClaude(reply))]).judge("t", "s", [], "")


def test_auto_order_decision_then_jev_then_claude(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("TYPESAFE_API_KEY", "j")
    g = gate_from_env(FakeClaude(ALL_HIGH))
    assert [type(x).__name__ for x in g.gates] == ["GeminiDecisionGate", "JevGate", "ClaudeFallbackGate"]
    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.delenv("TYPESAFE_API_KEY")
    assert isinstance(gate_from_env(FakeClaude(ALL_HIGH)), ClaudeFallbackGate)


def test_review_node_marks_claude_gate_not_independent_for_claude_writer(tmp_path):
    from test_routing import _team

    gate = FallbackGate([_decision(503), ClaudeFallbackGate(FakeClaude(ALL_HIGH), 0.7)])
    graph, _ = _team(tmp_path, gemini_down=True, gate=gate)  # writer on Claude, Gemini reviewers down
    from de_team.runtime import run_task

    out = run_task(graph, "x", approver=lambda r: False)
    rev = out["reviews"][0]
    assert rev["review_skipped"]
    assert rev["gate"]["name"] == "claude_fallback"
    assert rev["gate"]["calibrated"] is False and rev["gate"]["independent"] is False
    assert any(u.get("gate") == "claude_fallback" for u in out["usage"])


def test_gate_outage_with_reviewer_approval_is_not_a_pass(tmp_path):
    from test_routing import _team

    gate = FallbackGate([_decision(503), ClaudeFallbackGate(FakeClaude("garbage"))])
    graph, _ = _team(tmp_path, gemini_down=False, gate=gate)
    from de_team.runtime import run_task

    out = run_task(graph, "x", approver=lambda r: False)
    assert out["results"][0]["status"] == "rejected"
    assert any("quality gate unavailable" in i for i in out["results"][0]["reason"])


def test_failed_gate_attempts_are_logged(tmp_path):
    from test_routing import _team

    from de_team.runtime import run_task

    gate = FallbackGate([_decision(503), ClaudeFallbackGate(FakeClaude(ALL_HIGH), 0.7)])
    graph, _ = _team(tmp_path, gemini_down=False, gate=gate)
    out = run_task(graph, "x", approver=lambda r: False)
    errs = [u for u in out["usage"] if u.get("error")]
    assert errs and errs[0]["gate"] == "gemini-decision-1" and "503" in errs[0]["error"]


def test_budget_projects_worst_model_in_chain():
    from de_team.costs import Budget, BudgetedLLM, BudgetExceeded

    class Inner:
        model, fallbacks, max_tokens, last_usage = "gemini/gemini-4-hydrogen", ["anthropic/claude-haiku-5-5"], 16000, None

        def complete(self, s, u):
            return "{}"

    import os
    os.environ["GEMINI_FREE_TIER"] = "1"
    try:
        with pytest.raises(BudgetExceeded, match="claude-haiku"):
            BudgetedLLM(Inner(), Budget(0.001)).complete("s", "u")
    finally:
        del os.environ["GEMINI_FREE_TIER"]

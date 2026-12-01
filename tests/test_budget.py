import pytest
from helpers import APPROVE, author, lead_to, make_team

from de_team.costs import Budget, BudgetedLLM, BudgetExceeded
from de_team.runtime import run_task


class Inner:
    def __init__(self, model="anthropic/claude-sonnet-5-5", cost=0.4):
        self.model, self.max_tokens, self.cost, self.last_usage = model, 100, cost, None

    def complete(self, system, user):
        self.last_usage = {"model": self.model, "input_tokens": 10, "output_tokens": 5, "cost_usd": self.cost}
        return "{}"


def test_budget_blocks_before_overspending():
    b = Budget(1.0)
    BudgetedLLM(Inner(cost=0.6), b).complete("s", "u")
    assert b.spent == pytest.approx(0.6)
    b.spent = 0.9999  # next projected call (> $0.0001) must be refused before it runs
    inner = Inner()
    with pytest.raises(BudgetExceeded):
        BudgetedLLM(inner, b).complete("s" * 30000, "u")
    assert inner.last_usage is None  # call never happened


def test_no_cap_means_no_block():
    b = Budget(None)
    for _ in range(5):
        BudgetedLLM(Inner(cost=1.0), b).complete("s", "u")
    assert b.spent == pytest.approx(5.0)


def test_graph_stops_cleanly_on_budget(tmp_path):
    calls = {"n": 0}

    def responder(role, system, user):
        calls["n"] += 1
        if role.startswith("reviewer"):
            raise BudgetExceeded("cap")
        return lead_to("sql_dbt") if role == "lead" else author([{"path": "m.sql", "content": "select 1"}])

    _, graph, _ = make_team(tmp_path, responder)
    out = run_task(graph, "x", approver=lambda r: False)
    assert out["stopped"].startswith("budget")
    assert not (tmp_path / "ws/m.sql").exists()
    assert APPROVE  # helper import kept for symmetry

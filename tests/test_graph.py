import json

import httpx
from helpers import APPROVE, REJECT, author, lead_to, make_team
from langgraph.types import Command

from de_team.graph import new_run
from de_team.jev import JevGate
from de_team.runtime import pending_interrupt, run_task

GOOD = [{"path": "models/rev.sql", "content": "select customer_id, sum(amount) as revenue from raw.orders group by 1"}]


def test_happy_path_and_cross_provider_reviewer(tmp_path):
    def responder(role, system, user):
        if role == "lead":
            return lead_to("sql_dbt")
        if role.startswith("reviewer"):
            return APPROVE
        return author(GOOD)

    _, graph, llms = make_team(tmp_path, responder)
    out = run_task(graph, "revenue per customer", approver=lambda r: False)
    assert out["results"][0]["status"] == "accepted"
    assert (tmp_path / "ws/models/rev.sql").exists()
    roles = {x.role: x.model for x in llms}
    assert roles["sql_dbt"].startswith("openai/") and roles["reviewer:sql_dbt"].startswith("anthropic/")
    assert out["results"][0]["commit"]


def test_rework_then_accept(tmp_path):
    reviews = iter([REJECT, APPROVE])
    seen_feedback = []

    def responder(role, system, user):
        if role == "lead":
            return lead_to("etl")
        if role.startswith("reviewer"):
            return next(reviews)
        seen_feedback.append("missing incremental filter" in user)
        return author([{"path": "etl/job.py", "content": "print('ok')\n"}])

    _, graph, _ = make_team(tmp_path, responder)
    out = run_task(graph, "ingest", approver=lambda r: False)
    assert out["results"][0]["status"] == "accepted"
    assert seen_feedback == [False, True]  # second attempt received reviewer feedback


def test_max_two_reworks_then_reject(tmp_path):
    calls = {"author": 0}

    def responder(role, system, user):
        if role == "lead":
            return lead_to("docs")
        if role.startswith("reviewer"):
            return REJECT
        calls["author"] += 1
        return author([{"path": "README.md", "content": "# x"}])

    _, graph, _ = make_team(tmp_path, responder)
    out = run_task(graph, "docs", approver=lambda r: True)
    assert out["results"][0]["status"] == "rejected"
    assert calls["author"] == 3  # 1 attempt + 2 reworks
    assert not (tmp_path / "ws/README.md").exists()


def test_check_failures_trigger_rework(tmp_path):
    attempts = iter([author([{"path": "a.py", "content": "def f(:"}]), author([{"path": "a.py", "content": "x=1"}])])

    def responder(role, system, user):
        if role == "lead":
            return lead_to("etl")
        if role.startswith("reviewer"):
            return APPROVE
        return next(attempts)

    _, graph, _ = make_team(tmp_path, responder)
    out = run_task(graph, "x", approver=lambda r: False)
    assert out["results"][0]["status"] == "accepted"


def _destructive_responder(role, system, user):
    if role == "lead":
        return lead_to("sql_dbt")
    if role.startswith("reviewer"):
        return APPROVE
    return author([{"path": "migrations/001.sql", "content": "drop table raw.orders"}])


def test_destructive_needs_human_and_can_be_declined(tmp_path):
    _, graph, _ = make_team(tmp_path, _destructive_responder)
    state, config = new_run("cleanup")
    graph.invoke(state, config)
    req = pending_interrupt(graph, config)
    assert req and req["type"] == "approval" and req["destructive"]
    assert not (tmp_path / "ws/migrations/001.sql").exists()  # nothing applied before approval
    graph.invoke(Command(resume={"approve": False}), config)
    res = graph.get_state(config).values["results"][0]
    assert res["status"] == "declined_by_human"
    assert not (tmp_path / "ws/migrations/001.sql").exists()


def test_destructive_approved_is_applied(tmp_path):
    _, graph, _ = make_team(tmp_path, _destructive_responder)
    out = run_task(graph, "cleanup", approver=lambda r: True)
    assert out["results"][0]["status"] == "accepted"
    assert (tmp_path / "ws/migrations/001.sql").exists()


def test_jev_gate_uses_documented_api_and_can_block(tmp_path):
    sent = []

    def handler(request: httpx.Request):
        sent.append(request)
        body = json.loads(request.content)
        assert set(body["questions"]) == {"completes_task", "safe_to_apply"}
        assert all(q["type"] == "noul" for q in body["questions"].values())
        return httpx.Response(200, json={"model": "jev-1.14.0", "answers": {
            "completes_task": {"type": "noul", "noul": 0.2}, "safe_to_apply": {"type": "noul", "noul": 0.99}}})

    gate = JevGate("test-key", client=httpx.Client(transport=httpx.MockTransport(handler)))

    def responder(role, system, user):
        if role == "lead":
            return lead_to("sql_dbt")
        if role.startswith("reviewer"):
            return APPROVE
        return author(GOOD)

    _, graph, _ = make_team(tmp_path, responder, gate=gate)
    out = run_task(graph, "x", approver=lambda r: False)
    assert sent[0].url == "https://api.typesafe.ai/v1/systemone"
    assert sent[0].headers["authorization"] == "Bearer test-key"
    assert out["results"][0]["status"] == "rejected"  # Jev blocked all 3 attempts
    assert len(sent) == 3


def test_bad_lead_json_falls_back(tmp_path):
    def responder(role, system, user):
        if role == "lead":
            return "sorry, no json"
        if role.startswith("reviewer"):
            return APPROVE
        return author(GOOD)

    _, graph, _ = make_team(tmp_path, responder)
    out = run_task(graph, "x", approver=lambda r: False)
    assert out["results"][0]["agent"] == "sql_dbt"


def test_truncated_lead_reply_is_salvaged(tmp_path):
    truncated = ('{"plan": "p", "assignments": [{"agent": "etl", "task": "ler o CSV"}, '
                 '{"agent": "docs", "task": "README \\"curto\\""}, {"agent": "sql_dbt", "task": "modelo stg_ca')
    seen = []

    def responder(role, system, user):
        if role == "lead":
            return truncated
        if role.startswith("reviewer"):
            return APPROVE
        seen.append(role)
        return author([{"path": f"{role}/x.sql", "content": "select 1"}])

    _, graph, _ = make_team(tmp_path, responder)
    out = run_task(graph, "x", approver=lambda r: False)
    assert seen == ["etl", "docs"]  # the cut-off third assignment is dropped, the two complete ones run
    assert "salvaged 2" in out["plan"]


def test_fallbacks_prefer_newest():
    from de_team.config import load_config

    for path in ("config/agents.yaml", "config/agents.gemini-claude.yaml"):
        st = load_config(path).settings
        assert st.fallbacks_for("anthropic/claude-sonnet-5-5") == ["anthropic/claude-haiku-5-5"]
        gem = st.fallbacks_for("gemini/gemini-4-hydrogen")
        assert gem[:2] == ["gemini/gemini-3.8-flash", "gemini/gemini-3.5-flash-lite"]
        assert gem[-2:] == ["gemini/gemini-3.1-flash-lite", "gemini/gemini-2.5-flash-lite"]  # last resort only

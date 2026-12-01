import json
import types

import httpx
import pytest
from helpers import APPROVE, author, lead_to, make_team

from de_team.config import load_config, provider_family
from de_team.gates import DECISIONS_URL, CompositeGate, GeminiDecisionGate, gate_from_env
from de_team.jev import GateResult, JevGate, NullGate
from de_team.llm import LiteLLMClient
from de_team.runtime import run_task

FAKE_KEY = "fake-gemini-key-for-tests"


def decision_transport(scores, sent):
    def handler(request: httpx.Request):
        sent.append(request)
        body = json.loads(request.content)
        answers = {q: {"type": "noul", "noul": scores.get(q, 0.95), "confidence": 0.9} for q in body["questions"]}
        return httpx.Response(200, json={"answers": answers,
                                         "usage": {"total_input_tokens": 321, "total_output_tokens": 0}})
    return httpx.MockTransport(handler)


def test_decision_gate_request_shape_and_pass():
    sent = []
    g = GeminiDecisionGate(FAKE_KEY, client=httpx.Client(transport=decision_transport({}, sent)))
    r = g.judge("task", "summary", [{"path": "m.sql", "content": "select 1"}], "ok", "raw.orders:\n  - id")
    req = sent[0]
    assert str(req.url) == DECISIONS_URL and FAKE_KEY not in str(req.url)
    assert req.headers["x-goog-api-key"] == FAKE_KEY
    body = json.loads(req.content)
    assert body["model"] == "gemini-decision-1"
    assert set(body["questions"]) == {"completes_task", "safe_to_apply", "schema_ok", "no_destructive_unapproved"}
    assert "raw.orders" in body["input"] and "select 1" in body["input"]
    assert r.passed and r.usage["input_tokens"] == 321 and r.usage["output_tokens"] == 0
    assert r.usage["cost_usd"] == 0  # free tier default
    assert FAKE_KEY not in repr(g)


def test_decision_gate_fails_below_threshold():
    g = GeminiDecisionGate(FAKE_KEY, client=httpx.Client(transport=decision_transport({"schema_ok": 0.4}, [])))
    r = g.judge("t", "s", [], "n")
    assert not r.passed and "schema_ok" in r.reason


def test_decision_gate_http_error_hides_key():
    def handler(request):
        return httpx.Response(429, json={"error": {"message": "quota"}})
    g = GeminiDecisionGate(FAKE_KEY, client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(RuntimeError) as e:
        g.judge("t", "s", [], "n")
    assert "429" in str(e.value) and FAKE_KEY not in str(e.value)


def test_gate_from_env_modes(monkeypatch):
    for k in ("GEMINI_API_KEY", "TYPESAFE_API_KEY", "JEV_API_KEY", "QUALITY_GATE"):
        monkeypatch.delenv(k, raising=False)
    assert isinstance(gate_from_env(), NullGate)
    monkeypatch.setenv("TYPESAFE_API_KEY", "x")
    assert isinstance(gate_from_env(), JevGate)
    monkeypatch.setenv("GEMINI_API_KEY", "y")
    g = gate_from_env()  # auto: Decision 1 first, Jev only if Decision 1 errors
    assert [type(x) for x in g.gates] == [GeminiDecisionGate, JevGate]
    monkeypatch.setenv("QUALITY_GATE", "jev")
    assert isinstance(gate_from_env(), JevGate)
    monkeypatch.setenv("QUALITY_GATE", "both")
    assert isinstance(gate_from_env(), CompositeGate)
    monkeypatch.setenv("QUALITY_GATE", "none")
    assert isinstance(gate_from_env(), NullGate)
    monkeypatch.setenv("JEV_MIN_PASS", "0.9")
    monkeypatch.setenv("QUALITY_GATE", "auto")
    assert gate_from_env().gates[0].min_pass == 0.9


def test_composite_requires_all():
    class G:
        enabled = True

        def __init__(self, ok, name):
            self.ok, self.name = ok, name

        def judge(self, *a, **k):
            return GateResult(self.ok, {"x": 1.0 if self.ok else 0.1}, "" if self.ok else f"{self.name} no",
                              usage={"gate": self.name, "input_tokens": 1, "output_tokens": 0})
    r = CompositeGate([G(True, "a"), G(False, "b")]).judge("t", "s", [], "n")
    assert not r.passed and "b no" in r.reason and len(r.usage) == 2


def test_graph_logs_gate_and_llm_usage(tmp_path):
    from de_team.costs import CostLog

    sent = []
    gate = GeminiDecisionGate(FAKE_KEY, client=httpx.Client(transport=decision_transport({}, sent)))

    def responder(role, system, user):
        if role == "lead":
            return lead_to("sql_dbt")
        if role.startswith("reviewer"):
            return APPROVE
        return author([{"path": "m.sql", "content": "select 1"}])

    team, _, _ = make_team(tmp_path, responder, gate=gate)
    team.cost_log = CostLog(tmp_path / "costs.jsonl")
    graph = team.build()
    out = run_task(graph, "x", approver=lambda r: False)
    assert out["results"][0]["status"] == "accepted"
    lines = [json.loads(x) for x in (tmp_path / "costs.jsonl").read_text().splitlines()]
    gate_rows = [x for x in lines if x["kind"] == "gate"]
    assert gate_rows and gate_rows[0]["gate"] == "gemini-decision-1" and gate_rows[0]["input_tokens"] == 321
    assert out["cost"]["input_tokens"] >= 321
    assert FAKE_KEY not in (tmp_path / "costs.jsonl").read_text()
    rev = out["reviews"][0]
    assert rev["reviewer"].startswith("anthropic/") and rev["gate"]["scores"]["schema_ok"] == 0.95
    assert any("schema_ok" in line for line in out["log"])  # scores visible in the run log


def test_gate_input_shows_whole_small_files():
    from de_team.gates import build_state_text

    body = "x" * 5000 + "END_MARKER"
    assert "END_MARKER" in build_state_text("t", "s", [{"path": "a.py", "content": body}], "n")


def test_litellm_fallback_on_503(monkeypatch):
    import litellm

    tried = []

    def fake_completion(model, messages, temperature, **kw):
        tried.append(model)
        if model == "gemini/gemini-3.5-flash-lite":
            raise RuntimeError("503 Service Unavailable: model overloaded")
        msg = types.SimpleNamespace(content="ok")
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)],
                                     usage=types.SimpleNamespace(prompt_tokens=10, completion_tokens=2))
    monkeypatch.setattr(litellm, "completion", fake_completion)
    c = LiteLLMClient("gemini/gemini-3.5-flash-lite", fallbacks=["gemini/gemini-flash-lite-latest"])
    assert c.complete("s", "u") == "ok"
    assert tried == ["gemini/gemini-3.5-flash-lite", "gemini/gemini-flash-lite-latest"]
    assert c.last_usage["model"] == "gemini/gemini-flash-lite-latest" and c.last_usage["input_tokens"] == 10


def test_litellm_non_retryable_error_raises(monkeypatch):
    import litellm

    def boom(**kw):
        raise ValueError("invalid api key")
    monkeypatch.setattr(litellm, "completion", lambda model, messages, temperature, **kw: boom())
    with pytest.raises(ValueError):
        LiteLLMClient("gemini/a", fallbacks=["gemini/b"]).complete("s", "u")


def test_gemini_defaults_and_profile():
    cfg = load_config("config/agents.yaml")
    gem = [a for a in cfg.agents.values() if provider_family(a.model) == "gemini"]
    assert gem and all(a.model == "gemini/gemini-4-hydrogen" for a in gem)
    st = cfg.settings
    assert st.fallbacks_for("gemini/gemini-4-hydrogen", cross_vendor=True) == [
        "gemini/gemini-3.8-flash", "anthropic/claude-haiku-5-5"]  # writer chain, no flash-lite
    assert st.fallbacks_for("gemini/gemini-4-hydrogen") == ["gemini/gemini-3.8-flash"]  # reviewer: same vendor
    assert st.cross_reviewers_for("anthropic") == ["gemini/gemini-4-hydrogen"]
    prof = load_config("config/agents.gemini-claude.yaml")
    assert prof.providers_in_use() == {"gemini", "anthropic"}
    for a in prof.agents.values():
        assert provider_family(a.model) == "gemini" and provider_family(a.reviewer) == "anthropic"

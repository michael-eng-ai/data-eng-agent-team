from fastapi.testclient import TestClient
from typer.testing import CliRunner

from de_team.cli import app


def test_cli_check_config_fails_without_keys():
    r = CliRunner().invoke(app, ["check-config"])
    assert r.exit_code == 2


def test_cli_check_config_mock_ok():
    r = CliRunner().invoke(app, ["check-config", "--mock"])
    assert r.exit_code == 0, r.output
    assert "cross-provider rule satisfied" in r.output


def test_cli_run_mock(tmp_path, monkeypatch):
    monkeypatch.setenv("DE_TEAM_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("DE_TEAM_DUCKDB", str(tmp_path / "ws/w.duckdb"))
    r = CliRunner().invoke(app, ["run", "--mock", "crie um modelo dbt de receita"])
    assert r.exit_code == 0, r.output
    assert "accepted" in r.output


def test_web_mock(tmp_path, monkeypatch):
    monkeypatch.setenv("DE_TEAM_MOCK", "1")
    monkeypatch.setenv("DE_TEAM_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("DE_TEAM_DUCKDB", str(tmp_path / "ws/w.duckdb"))
    from de_team import web

    web._graph.cache_clear()
    c = TestClient(web.app)
    assert c.get("/healthz").json() == {"ok": True}
    assert "agent team" in c.get("/").text
    d = c.post("/api/run", json={"task": "airflow dag diario"}).json()
    assert d["results"][0]["agent"] == "orchestration"
    assert d["pending_approval"] is None

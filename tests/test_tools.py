import pytest

from de_team.checks import check_artifacts
from de_team.tools.dbt import run_dbt
from de_team.tools.git_tools import commit_on_branch
from de_team.tools.python_sandbox import run_python
from de_team.tools.sql import ReadOnlySQL, ReadOnlyViolation, create_sample_warehouse, is_read_only
from de_team.tools.workspace import Workspace, WorkspaceError


@pytest.mark.parametrize("sql,ok", [
    ("select * from raw.orders", True),
    ("with x as (select 1) select * from x", True),
    ("select 1 union all select 2", True),
    ("drop table raw.orders", False),
    ("delete from raw.orders", False),
    ("select 1; drop table raw.orders", False),
    ("insert into raw.orders values (1,1,1,'x')", False),
    ("create table t as select 1", False),
    ("update raw.orders set amount = 0", False),
])
def test_is_read_only(sql, ok):
    assert is_read_only(sql) is ok


def test_readonly_sql_runner(tmp_path):
    db = tmp_path / "w.duckdb"
    create_sample_warehouse(db)
    ro = ReadOnlySQL(db)
    assert ro.query("select count(*) from raw.orders") == [(3,)]
    assert "raw.orders" in ro.schema()
    with pytest.raises(ReadOnlyViolation):
        ro.query("drop table raw.orders")


def test_workspace_confinement(tmp_path):
    ws = Workspace(tmp_path)
    ws.write("models/a.sql", "select 1")
    assert ws.read("models/a.sql") == "select 1"
    for bad in ("../x", "/etc/passwd", "a/../../x", ".git/config"):
        with pytest.raises(WorkspaceError):
            ws.write(bad, "x")


def test_python_sandbox_scrubs_env(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "should-not-leak")
    r = run_python("import os; print(os.environ.get('OPENAI_API_KEY'))", str(tmp_path))
    assert r.returncode == 0 and r.stdout.strip() == "None"
    r = run_python("while True: pass", str(tmp_path), timeout=1)
    assert r.timed_out


def test_dbt_guard(tmp_path):
    with pytest.raises(PermissionError, match="approval"):
        run_dbt(["run"], tmp_path)
    with pytest.raises(PermissionError, match="not allowed"):
        run_dbt(["clean"], tmp_path)


def test_git_only_agent_branches(tmp_path):
    with pytest.raises(PermissionError):
        commit_on_branch(tmp_path, "main", "m", [])
    (tmp_path / "f.txt").write_text("x")
    sha = commit_on_branch(tmp_path, "agents/abc", "m", ["f.txt"])
    assert sha


def test_checks():
    r = check_artifacts([{"path": "a.py", "content": "def f(:\n"}], [])
    assert not r.ok and "syntax" in r.errors[0]
    r = check_artifacts([{"path": "../a.sql", "content": "select 1"}], [])
    assert not r.ok
    r = check_artifacts([{"path": "m.sql", "content": "select * from {{ ref('stg') }}"}], [])
    assert r.ok and not r.destructive
    r = check_artifacts([{"path": "mig.sql", "content": "drop table raw.orders"}], ["terraform apply"])
    assert r.ok and len(r.destructive) == 2
    r = check_artifacts([{"path": "c.py", "content": "API_KEY = '" + "sk-" + "x" * 24 + "'"}], [])
    assert not r.ok and "secret" in r.errors[0]

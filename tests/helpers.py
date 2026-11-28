import json

from de_team.config import load_config
from de_team.graph import Team
from de_team.llm import FakeLLM
from de_team.tools.workspace import Workspace


def make_team(tmp_path, responder, gate=None, git_commit=True):
    cfg = load_config("config/agents.yaml")
    created = []

    def factory(model, role):
        llm = FakeLLM(model, role, responder)
        created.append(llm)
        return llm

    kw = {"gate": gate} if gate else {}
    team = Team(cfg=cfg, llm_factory=factory, workspace=Workspace(tmp_path / "ws"), git_commit=git_commit, **kw)
    return team, team.build(), created


def lead_to(agent):
    return json.dumps({"plan": "p", "assignments": [{"agent": agent, "task": "do it"}]})


def author(files, commands=()):
    return json.dumps({"summary": "s", "files": files, "commands": list(commands)})


APPROVE = json.dumps({"verdict": "approve", "blocking_issues": [], "notes": "ok"})
REJECT = json.dumps({"verdict": "request_changes", "blocking_issues": ["missing incremental filter"]})

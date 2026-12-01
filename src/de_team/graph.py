"""LangGraph workflow:

lead -> next -> author -> checks -> review (cross-provider, + decision gate: Gemini Decision 1 / Jev)
                 ^          |            |
                 |          +--rework----+   (max_rework, shared by checks and review)
                 |                       v
                 +---- apply <- human_approval (only if destructive) <- approved
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from . import prompts
from .checks import check_artifacts
from .config import TeamConfig, provider_family
from .costs import BudgetExceeded, CostLog
from .jev import JudgeGate, NullGate
from .llm import LLM, parse_json
from .tools.git_tools import commit_on_branch
from .tools.workspace import Workspace


class TeamState(TypedDict, total=False):
    run_id: str
    task: str
    plan: str
    queue: list[dict]
    current: dict | None
    output: dict
    checks: dict
    review: dict
    feedback: list[str]
    rework: int
    results: list[dict]
    log: list[str]
    approved: bool
    usage: list[dict]
    reviews: list[dict]
    served_by: str


LLMFactory = Callable[[str, str], LLM]  # (model, role) -> LLM


@dataclass
class Team:
    cfg: TeamConfig
    llm_factory: LLMFactory
    workspace: Workspace
    schema: str = "(none)"
    gate: JudgeGate = field(default_factory=NullGate)
    git_commit: bool = True
    cost_log: CostLog = field(default_factory=lambda: CostLog(None))

    # ---------- helpers ----------
    def _log(self, state: TeamState, msg: str) -> list[str]:
        return [*state.get("log", []), msg]

    def _usage(self, state: TeamState, role: str, kind: str, usage) -> list[dict]:
        out = list(state.get("usage", []))
        for u in ([usage] if isinstance(usage, dict) else (usage or [])):
            out.append(self.cost_log.record(state.get("run_id", "?"), role, kind, u))
        return out

    # ---------- nodes ----------
    def lead(self, state: TeamState) -> dict:
        roster = "\n".join(f"- {n}: {a.description}" for n, a in self.cfg.agents.items())
        llm = self.llm_factory(self.cfg.lead_model, "lead")
        assignments, plan, reply = [], "", ""
        try:
            reply = llm.complete(prompts.LEAD.format(roster=roster), state["task"])
            data = parse_json(reply)
            plan = str(data.get("plan", ""))
            assignments = [a for a in data.get("assignments", [])
                           if isinstance(a, dict) and a.get("agent") in self.cfg.agents]
        except BudgetExceeded:
            raise
        except Exception as e:  # bad/truncated JSON from the lead: salvage complete assignments
            assignments = salvage_assignments(reply, set(self.cfg.agents))
            plan = (f"lead reply was not valid JSON ({e}); salvaged {len(assignments)} assignment(s)"
                    if assignments else f"lead reply unusable ({e}); routing whole task to one agent")
        if not assignments:
            first = "sql_dbt" if "sql_dbt" in self.cfg.agents else next(iter(self.cfg.agents))
            assignments = [{"agent": first, "task": state["task"]}]
        return {"plan": plan, "queue": assignments, "results": state.get("results", []),
                "usage": self._usage(state, "lead", "llm", getattr(llm, "last_usage", None)),
                "log": self._log(state, f"lead: {len(assignments)} assignment(s) -> "
                                        + ", ".join(a["agent"] for a in assignments))}

    def next_assignment(self, state: TeamState) -> dict:
        queue = list(state.get("queue", []))
        if not queue:
            return {"current": None}
        cur = queue.pop(0)
        return {"current": cur, "queue": queue, "rework": 0, "feedback": [], "output": {}, "review": {},
                "served_by": "",
                "checks": {}, "approved": False}

    def author(self, state: TeamState) -> dict:
        cur = state["current"]
        spec = self.cfg.agents[cur["agent"]]
        llm = self.llm_factory(spec.model, cur["agent"])
        user = f"Overall request: {state['task']}\nYour assignment: {cur['task']}"
        if state.get("feedback"):
            user += "\n\nYour previous attempt was rejected. Fix ALL of these blocking issues:\n- " + \
                    "\n- ".join(state["feedback"])
            if state.get("output"):
                user += "\n\nPrevious attempt:\n" + json.dumps(state["output"])[:12000]
        system = prompts.AUTHOR.format(name=spec.name, description=spec.description, schema=self.schema[:6000])
        try:
            out = parse_json(llm.complete(system, user))
        except BudgetExceeded:
            raise
        except Exception as e:
            out = {"summary": f"invalid reply: {e}", "files": [], "commands": []}
        out.setdefault("files", [])
        out.setdefault("commands", [])
        lu = getattr(llm, "last_usage", None) or {}
        served = lu.get("model") or spec.model
        note = "" if served == spec.model else f" [fallback from {spec.model}]"
        return {"output": out, "served_by": served,
                "usage": self._usage(state, spec.name, "llm", getattr(llm, "last_usage", None)),
                "log": self._log(state, f"{spec.name} ({served}{note}) wrote "
                                        f"{len(out['files'])} file(s), attempt {state.get('rework', 0) + 1}")}

    def checks(self, state: TeamState) -> dict:
        out = state["output"]
        rep = check_artifacts([f for f in out.get("files", []) if isinstance(f, dict)],
                              [str(c) for c in out.get("commands", [])])
        return {"checks": rep.as_dict(), "log": self._log(state, f"checks: ok={rep.ok} errors={len(rep.errors)} "
                                                                f"destructive={len(rep.destructive)}")}

    def reviewer_candidates(self, spec, served: str) -> list[str]:
        fam = provider_family(served)
        if provider_family(spec.reviewer) != fam:
            return [spec.reviewer]
        return self.cfg.settings.cross_reviewers_for(fam)

    def review(self, state: TeamState) -> dict:
        cur = state["current"]
        spec = self.cfg.agents[cur["agent"]]
        served = state.get("served_by") or spec.model
        fam = provider_family(served)
        role = f"reviewer:{cur['agent']}"
        user = (f"Task: {cur['task']}\n\nDeterministic checks: {json.dumps(state['checks'])}\n\n"
                f"Proposed work:\n{json.dumps(state['output'])[:20000]}")
        usage, rv, reviewer_used, errors = list(state.get("usage", [])), None, None, []
        for model in self.reviewer_candidates(spec, served):
            assert provider_family(model) != fam  # never same-manufacturer review
            llm = self.llm_factory(model, role)
            try:
                reply = llm.complete(prompts.REVIEWER, user)
            except BudgetExceeded:
                raise
            except Exception as e:  # provider down: try the next different-vendor reviewer
                errors.append(f"{model}: {type(e).__name__}: {str(e)[:120]}")
                usage = self._usage({**state, "usage": usage}, role, "llm", getattr(llm, "last_usage", None))
                continue
            lu = getattr(llm, "last_usage", None)
            usage = self._usage({**state, "usage": usage}, role, "llm", lu)
            reviewer_used = (lu or {}).get("model") or model
            try:
                rv = parse_json(reply)
            except Exception as e:
                rv = {"verdict": "request_changes", "blocking_issues": [f"reviewer reply unusable: {e}"]}
            break
        skipped = rv is None
        if skipped:
            why = (f"no reviewer from a manufacturer other than '{fam}' was available"
                   + (": " + "; ".join(errors) if errors else " (none configured)"))
            rv = {"verdict": "skipped", "blocking_issues": [], "skip_reason": why}
            verdict, issues = "skipped", []
        else:
            verdict = "approve" if str(rv.get("verdict", "")).lower() == "approve" else "request_changes"
            issues = [str(i) for i in rv.get("blocking_issues", []) or []]
        if verdict in ("approve", "skipped") and self.gate.enabled:
            gname = getattr(self.gate, "name", "gate")
            try:
                files = [f for f in state["output"].get("files", []) if isinstance(f, dict)]
                g = self.gate.judge(cur["task"], str(state["output"].get("summary", "")), files,
                                    str(rv.get("notes", "")), self.schema)
                served_gate = getattr(g, "served_by", gname)
                ginfo = {"name": served_gate, "passed": g.passed, "scores": g.scores, "reason": g.reason}
                if served_gate == "claude_fallback":
                    gm = (g.usage or {}).get("model", "") if isinstance(g.usage, dict) else ""
                    ginfo["calibrated"] = False
                    ginfo["independent"] = provider_family(gm or "anthropic/x") != fam
                    ginfo["fallback_errors"] = getattr(g, "fallback_errors", [])
                rv["gate"] = ginfo
                failed = [{"gate": e.split(":")[0], "model": None, "input_tokens": 0, "output_tokens": 0,
                           "cost_usd": 0.0, "error": e} for e in getattr(g, "fallback_errors", [])]
                usage = self._usage({**state, "usage": usage}, f"gate:{cur['agent']}", "gate", failed)
                usage = self._usage({**state, "usage": usage}, f"gate:{cur['agent']}", "gate", g.usage)
                if not g.passed:
                    verdict, issues = "request_changes", issues + [g.reason]
                elif verdict == "skipped":
                    verdict = "approve"  # no cross-vendor review possible; the gate alone vouched for it
            except BudgetExceeded:
                raise
            except Exception as e:  # every gate failed: never a pass
                failed = [{"gate": x.split(":")[0], "model": None, "input_tokens": 0, "output_tokens": 0,
                           "cost_usd": 0.0, "error": x} for x in getattr(self.gate, "last_errors", [])]
                usage = self._usage({**state, "usage": usage}, f"gate:{cur['agent']}", "gate", failed)
                rv["gate"] = {"name": gname, "passed": False, "error": str(e)[:300]}
                verdict, issues = "request_changes", issues + [f"quality gate unavailable: {str(e)[:200]}"]
        if verdict == "skipped":  # neither an independent reviewer nor a working gate: do not accept
            verdict, issues = "request_changes", ["no independent check available: " + rv["skip_reason"]]
        rv["verdict"], rv["blocking_issues"], rv["reviewer_model"] = verdict, issues, reviewer_used
        rv["review_skipped"] = skipped
        gate_note = ""
        if rv.get("gate"):
            gt = rv["gate"]
            gate_note = f" | gate {gt['name']}: " + ("error" if gt.get("error")
                                                    else "pass" if gt["passed"] else "fail")
            if gt.get("calibrated") is False:
                gate_note += f" (uncalibrated, independent={gt.get('independent')})"
            if gt.get("scores"):
                gate_note += " " + json.dumps({k: round(v, 2) for k, v in gt["scores"].items()})
        history = [*state.get("reviews", []), {"agent": cur["agent"], "attempt": state.get("rework", 0) + 1,
                                               "writer": served, "reviewer": reviewer_used,
                                               "review_skipped": skipped, "skip_reason": rv.get("skip_reason"),
                                               "verdict": verdict, "issues": issues, "gate": rv.get("gate")}]
        return {"review": rv, "usage": usage, "reviews": history,
                "log": self._log(state, (f"review SKIPPED ({rv['skip_reason']})" if skipped
                                         else f"review by {reviewer_used}") + f": {verdict}{gate_note}"
                                                     + (f" ({len(issues)} issue(s))" if issues else ""))}

    def rework(self, state: TeamState) -> dict:
        fb = list(state.get("checks", {}).get("errors", [])) if not state["checks"].get("ok", True) else []
        fb += state.get("review", {}).get("blocking_issues", [])
        return {"rework": state.get("rework", 0) + 1, "feedback": fb or ["unspecified rejection"]}

    def reject(self, state: TeamState) -> dict:
        cur = state["current"]
        res = {"agent": cur["agent"], "task": cur["task"], "status": "rejected",
               "reason": state.get("review", {}).get("blocking_issues") or state["checks"].get("errors"),
               "output": state.get("output")}
        return {"results": [*state.get("results", []), res],
                "log": self._log(state, f"{cur['agent']}: rejected after {state.get('rework', 0)} rework(s)")}

    def human_approval(self, state: TeamState) -> dict:
        destructive = state["checks"].get("destructive", [])
        if not destructive or not self.cfg.settings.require_human_approval_for_destructive:
            return {"approved": True}
        answer = interrupt({"type": "approval", "agent": state["current"]["agent"], "destructive": destructive,
                            "summary": state["output"].get("summary", "")})
        ok = bool(answer.get("approve")) if isinstance(answer, dict) else bool(answer)
        return {"approved": ok, "log": self._log(state, f"human approval: {'yes' if ok else 'no'}")}

    def apply(self, state: TeamState) -> dict:
        cur, out = state["current"], state["output"]
        written = []
        for f in out.get("files", []):
            self.workspace.write(str(f["path"]), str(f.get("content", "")))
            written.append(str(f["path"]))
        if out.get("commands"):
            rb = f"runs/{state['run_id']}/RUNBOOK_{cur['agent']}.md"
            self.workspace.write(rb, "# Commands for a human to run (not executed by agents)\n\n" +
                                 "\n".join(f"```bash\n{c}\n```" for c in out["commands"]))
            written.append(rb)
        sha = None
        if self.git_commit and written:
            try:
                sha = commit_on_branch(self.workspace.root, f"agents/{state['run_id']}",
                                       f"[{cur['agent']}] {cur['task'][:60]}", written)
            except Exception as e:
                sha = f"git error: {e}"
        res = {"agent": cur["agent"], "task": cur["task"], "status": "accepted", "files": written,
               "commit": sha, "reviewer": state["review"].get("reviewer_model"),
               "summary": out.get("summary", "")}
        return {"results": [*state.get("results", []), res],
                "log": self._log(state, f"{cur['agent']}: accepted, {len(written)} file(s) written")}

    def declined(self, state: TeamState) -> dict:
        cur = state["current"]
        res = {"agent": cur["agent"], "task": cur["task"], "status": "declined_by_human",
               "destructive": state["checks"].get("destructive")}
        return {"results": [*state.get("results", []), res]}

    # ---------- routing ----------
    def after_next(self, state: TeamState) -> str:
        return "author" if state.get("current") else END

    def after_checks(self, state: TeamState) -> str:
        if state["checks"].get("ok"):
            return "review"
        return "rework" if state.get("rework", 0) < self.cfg.settings.max_rework else "reject"

    def after_review(self, state: TeamState) -> str:
        if state["review"].get("verdict") == "approve":
            return "human_approval"
        return "rework" if state.get("rework", 0) < self.cfg.settings.max_rework else "reject"

    def after_approval(self, state: TeamState) -> str:
        return "apply" if state.get("approved") else "declined"

    def build(self, checkpointer: Any = None):
        g = StateGraph(TeamState)
        for name in ("lead", "next_assignment", "author", "checks", "review", "rework", "reject",
                     "human_approval", "apply", "declined"):
            g.add_node(name, getattr(self, name))
        g.add_edge(START, "lead")
        g.add_edge("lead", "next_assignment")
        g.add_conditional_edges("next_assignment", self.after_next, ["author", END])
        g.add_edge("author", "checks")
        g.add_conditional_edges("checks", self.after_checks, ["review", "rework", "reject"])
        g.add_conditional_edges("review", self.after_review, ["human_approval", "rework", "reject"])
        g.add_edge("rework", "author")
        g.add_conditional_edges("human_approval", self.after_approval, ["apply", "declined"])
        for n in ("apply", "declined", "reject"):
            g.add_edge(n, "next_assignment")
        return g.compile(checkpointer=checkpointer or MemorySaver())


_PAIR = re.compile(r'\{\s*"agent"\s*:\s*"([a-z_]+)"\s*,\s*"task"\s*:\s*"((?:[^"\\]|\\.)*)"\s*\}', re.S)


def salvage_assignments(reply: str, valid: set[str]) -> list[dict]:
    """Recover every complete {"agent": ..., "task": ...} object from a truncated lead reply."""
    out = []
    for agent, task in _PAIR.findall(reply or ""):
        if agent in valid:
            try:
                task = json.loads(f'"{task}"')
            except json.JSONDecodeError:
                pass
            out.append({"agent": agent, "task": task})
    return out


def new_run(task: str) -> tuple[dict, dict]:
    run_id = uuid.uuid4().hex[:8]
    return ({"run_id": run_id, "task": task, "results": [], "log": [], "usage": [], "reviews": []},
            {"configurable": {"thread_id": run_id}, "recursion_limit": 200})

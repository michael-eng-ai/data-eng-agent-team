"""Second quality gate after the cross-provider reviewer approves.

Decision models answer typed questions (noul = yes/no probability, choice, score). They cannot write or
extract free text, so they gate; the LLM agents still do the work. Code owns the threshold.

Gates:
- GeminiDecisionGate (default when GEMINI_API_KEY is set): Gemini Decision 1, Decisions API (beta).
  Verified from https://aistudio.google.com/docs/models/gemini-decision-1 and
  https://aistudio.google.com/api-reference/decisions (Dec 2026):
    POST https://generativelanguage.googleapis.com/v1beta/decisions
    header x-goog-api-key: $GEMINI_API_KEY   (we use the header, so the key never appears in URLs/logs)
    body {"model": "gemini-decision-1", "input": <text>, "questions": {id: {"type": "noul"|"choice"|"score",
          "instructions": ..., "criteria": ...}}}
    reply {"answers": {id: {"type": "noul", "noul": p, "confidence": c}}, "usage": {"total_input_tokens": n,
           "total_output_tokens": 0, ...}}
  Price: free tier free of charge (Google may use free-tier data to improve products); paid $0.10 / 1M input.
- JevGate (TypeSafe), optional, see jev.py.

- ClaudeFallbackGate: when the gate above errors (timeout, 5xx, 429, auth, unparseable reply), the SAME
  questions go to Claude (GATE_FALLBACK_MODEL, default anthropic/claude-haiku-5-5), JSON-only answers,
  same GATE_MIN_PASS. Logged as gate=claude_fallback with real tokens/cost and calibrated=false (an LLM's
  stated probability is not a calibrated decision-model probability). A failed gate is never a pass.

QUALITY_GATE env: auto (default) | gemini_decision | jev | both | none
  auto = Gemini Decision 1 if GEMINI_API_KEY, then Jev if TYPESAFE_API_KEY, then the Claude fallback.
  GATE_FALLBACK_MODEL="" disables the Claude fallback.
"""

from __future__ import annotations

import json
import os

import httpx

from .jev import GateResult, JevGate, JudgeGate, NullGate

DECISIONS_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
DECISION_PRICE_PER_M = float(os.environ.get("GEMINI_DECISION_PRICE_PER_M", "0"))  # 0 = free tier

DECISION_QUESTIONS = {
    "completes_task": {
        "type": "noul",
        "instructions": "The proposed output fully addresses the task described in the input.",
    },
    "safe_to_apply": {
        "type": "noul",
        "instructions": "Applying the proposed files is safe: no data is deleted or overwritten by accident "
                        "and no secrets are hard-coded.",
    },
    "schema_ok": {
        "type": "noul",
        "instructions": "Every table and column the proposed SQL or code reads exists in the warehouse schema "
                        "given in the input, or is created by the proposed files themselves.",
    },
    "no_destructive_unapproved": {
        "type": "noul",
        "instructions": "The proposed output does not run any destructive operation (DROP, DELETE, TRUNCATE, "
                        "terraform destroy/apply, dbt run against production) without leaving it for explicit "
                        "human approval.",
    },
}


def min_pass_from_env() -> float:
    return float(os.environ.get("GATE_MIN_PASS") or os.environ.get("JEV_MIN_PASS") or "0.7")


def build_state_text(task: str, summary: str, files: list[dict] | list[str], review_notes: str,
                     schema: str = "", max_file_chars: int = 8000, max_total: int = 40000) -> str:
    """Input for the decision model. Big enough to show whole files (a 1.5k-char cut made Decision 1
    answer completes_task ~low on files it could not fully see), small enough to stay focused."""
    parts = [f"TASK:\n{task[:2000]}", f"OUTPUT SUMMARY:\n{summary[:2000]}"]
    if schema:
        parts.append(f"WAREHOUSE SCHEMA:\n{schema[:4000]}")
    used = sum(len(p) for p in parts)
    for f in files:
        if isinstance(f, dict):
            block = f"FILE {f.get('path')}:\n{str(f.get('content', ''))[:max_file_chars]}"
        else:
            block = f"FILE {f}"
        if used + len(block) > max_total:
            parts.append("(more files omitted)")
            break
        parts.append(block)
        used += len(block)
    parts.append(f"REVIEWER NOTES:\n{review_notes[:1000]}")
    return "\n\n".join(parts)


class GeminiDecisionGate:
    enabled = True
    name = "gemini-decision-1"

    def __init__(self, api_key: str, model: str = "gemini-decision-1", min_pass: float = 0.7,
                 client: httpx.Client | None = None, timeout: float = 30.0,
                 questions: dict | None = None):
        self._key = api_key
        self.model = model
        self.min_pass = min_pass
        self.client = client or httpx.Client(timeout=timeout)
        self.questions = questions or DECISION_QUESTIONS

    def __repr__(self) -> str:  # never show the key
        return f"GeminiDecisionGate(model={self.model!r}, min_pass={self.min_pass})"

    def judge(self, task, summary, files, review_notes, schema: str = "") -> GateResult:
        body = {"model": self.model, "input": build_state_text(task, summary, files, review_notes, schema),
                "questions": self.questions}
        resp = self.client.post(DECISIONS_URL, headers={"x-goog-api-key": self._key,
                                                        "Content-Type": "application/json"},
                                content=json.dumps(body))
        if resp.status_code >= 400:
            # do not echo request (it has the key header); body of the error is safe to show
            raise RuntimeError(f"Gemini Decisions API HTTP {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        fb = data.get("prompt_feedback") or data.get("promptFeedback") or {}
        if fb.get("block_reason"):
            return GateResult(False, {}, f"input blocked by Gemini: {fb.get('block_reason')}",
                              usage=self._usage(data))
        answers = data.get("answers", {})
        scores = {}
        for qid, q in self.questions.items():
            a = answers.get(qid) or {}
            if q["type"] == "noul":
                scores[qid] = float(a.get("noul", 0.0))
            else:  # choice/score: use confidence of the winning outcome
                scores[qid] = float(a.get("confidence", 0.0))
        failing = [k for k, v in scores.items() if v < self.min_pass]
        reason = ("Gemini Decision 1 below threshold for: " + ", ".join(failing)) if failing else "ok"
        return GateResult(not failing, scores, reason, usage=self._usage(data))

    def _usage(self, data: dict) -> dict:
        u = data.get("usage") or {}
        tin = int(u.get("total_input_tokens") or 0)
        return {"gate": self.name, "model": self.model, "input_tokens": tin,
                "output_tokens": int(u.get("total_output_tokens") or 0),
                "cost_usd": round(tin / 1_000_000 * DECISION_PRICE_PER_M, 8)}


class CompositeGate:
    """All gates must pass (used for QUALITY_GATE=both)."""

    enabled = True

    def __init__(self, gates: list[JudgeGate]):
        self.gates = gates
        self.name = "+".join(getattr(g, "name", type(g).__name__) for g in gates)

    def judge(self, task, summary, files, review_notes, schema: str = "") -> GateResult:
        scores, reasons, usage, ok = {}, [], [], True
        for g in self.gates:
            r = g.judge(task, summary, files, review_notes, schema)
            scores.update({f"{getattr(g, 'name', 'gate')}.{k}": v for k, v in r.scores.items()})
            if r.usage:
                usage.append(r.usage)
            if not r.passed:
                ok = False
                reasons.append(r.reason)
        return GateResult(ok, scores, "; ".join(reasons) or "ok", usage=usage)


CLAUDE_GATE_SYSTEM = """You are a strict quality gate for data-engineering work. Answer ONLY with a JSON object,
no prose, no code fences. For each question id give:
- type noul: {"p": <probability 0..1 that the statement is TRUE>}
- type choice: {"choice": "<one of the options>", "p": <confidence 0..1>}
- type score: {"score": <number>, "p": <confidence 0..1>}
Be skeptical: if you cannot verify a statement from the input, give a low p."""


class ClaudeFallbackGate:
    """Same questions as Decision 1, answered by a Claude model. Not calibrated."""

    enabled = True
    name = "claude_fallback"

    def __init__(self, llm, min_pass: float = 0.7, questions: dict | None = None):
        self.llm = llm  # anything with complete(system, user) and optional last_usage
        self.min_pass = min_pass
        self.questions = questions or DECISION_QUESTIONS

    def judge(self, task, summary, files, review_notes, schema: str = "") -> GateResult:
        from .llm import parse_json

        qs = {k: {kk: v for kk, v in q.items() if kk in ("type", "instructions", "criteria", "options")}
              for k, q in self.questions.items()}
        user = (build_state_text(task, summary, files, review_notes, schema)
                + "\n\nQUESTIONS:\n" + json.dumps(qs, ensure_ascii=False))
        reply = self.llm.complete(CLAUDE_GATE_SYSTEM, user)
        lu = dict(getattr(self.llm, "last_usage", None) or {})
        usage = {**lu, "gate": self.name, "calibrated": False}
        data = parse_json(reply)  # raises on non-JSON: caller treats it as a failed gate
        scores = {}
        for qid in self.questions:
            a = data.get(qid)
            p = a.get("p") if isinstance(a, dict) else a
            if not isinstance(p, (int, float)) or not 0 <= float(p) <= 1:
                raise ValueError(f"claude_fallback gate: missing/invalid answer for {qid!r}")
            scores[qid] = float(p)
        failing = [k for k, v in scores.items() if v < self.min_pass]
        reason = ("Claude fallback gate (uncalibrated) below threshold for: " + ", ".join(failing)
                  if failing else "ok")
        return GateResult(not failing, scores, reason, usage=usage)


class FallbackGate:
    """Try gates in order; the next one runs only if the previous one ERRORED (a low score is a real fail).
    If every gate errors, raise: the review node turns that into request_changes, never a pass."""

    enabled = True

    def __init__(self, gates: list[JudgeGate]):
        self.gates = gates
        self.name = " -> ".join(getattr(g, "name", type(g).__name__) for g in gates)
        self.last_errors: list[str] = []

    def judge(self, task, summary, files, review_notes, schema: str = "") -> GateResult:
        errors = []
        for g in self.gates:
            try:
                r = g.judge(task, summary, files, review_notes, schema)
            except Exception as e:  # noqa: BLE001 - provider outage, auth, parse: try the next gate
                if type(e).__name__ == "BudgetExceeded":
                    raise
                errors.append(f"{getattr(g, 'name', 'gate')}: {type(e).__name__}: {str(e)[:200]}")
                continue
            self.last_errors = errors
            if errors:
                r.reason = f"{r.reason} (served by {getattr(g, 'name', 'gate')} after: {'; '.join(errors)})"
            r.served_by = getattr(g, "name", "gate")
            r.fallback_errors = errors
            return r
        self.last_errors = errors
        raise RuntimeError("all quality gates failed: " + "; ".join(errors))


def gate_from_env(fallback_llm=None) -> JudgeGate:
    mode = os.environ.get("QUALITY_GATE", "auto").strip().lower()
    gkey = os.environ.get("GEMINI_API_KEY")
    jkey = os.environ.get("TYPESAFE_API_KEY") or os.environ.get("JEV_API_KEY")
    mp = min_pass_from_env()

    def gem():
        return GeminiDecisionGate(gkey, os.environ.get("GEMINI_DECISION_MODEL", "gemini-decision-1"), mp)

    def jev():
        return JevGate(jkey, os.environ.get("JEV_MODEL", "jev-latest"), mp)

    if mode == "none":
        return NullGate()
    if mode == "gemini_decision":
        primary = [gem()] if gkey else []
    elif mode == "jev":
        primary = [jev()] if jkey else []
    elif mode == "both":
        gates = ([gem()] if gkey else []) + ([jev()] if jkey else [])
        primary = [CompositeGate(gates)] if len(gates) > 1 else gates
    else:  # auto
        primary = ([gem()] if gkey else []) + ([jev()] if jkey else [])
    chain = primary + ([ClaudeFallbackGate(fallback_llm, mp)] if fallback_llm is not None else [])
    if not chain:
        return NullGate()
    return chain[0] if len(chain) == 1 else FallbackGate(chain)

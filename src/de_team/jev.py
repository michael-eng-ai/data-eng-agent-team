"""Optional Jev judge gate (TypeSafe System One model).

Verified against https://docs.typesafe.ai (quick start + API reference, Nov 2026):
  POST https://api.typesafe.ai/v1/systemone
  Authorization: Bearer $TYPESAFE_API_KEY
  body: {"model": "jev-latest", "state": <str|obj>, "questions": {name: {"type": "noul", "instructions": ...}}}
  reply: {"model": "...", "answers": {name: {"type": "noul", "noul": 0.0-1.0}}, "usage": {...}}

Jev does not write or plan; it answers narrow yes/no questions. Here it is a second gate after the
cross-provider reviewer approves: "does the output complete the task?" and "is it safe to apply?".
Code owns the threshold (JEV_MIN_PASS). Agent output is untrusted input; Jev is one layer, not the only one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

import httpx

JEV_URL = "https://api.typesafe.ai/v1/systemone"


@dataclass
class GateResult:
    passed: bool
    scores: dict[str, float] = field(default_factory=dict)
    reason: str = ""
    usage: dict | list | None = None


class JudgeGate(Protocol):
    enabled: bool

    def judge(self, task: str, summary: str, files: list, review_notes: str, schema: str = "") -> GateResult: ...


class NullGate:
    enabled = False
    name = "none"

    def judge(self, task, summary, files, review_notes, schema: str = "") -> GateResult:
        return GateResult(passed=True, reason="jev disabled")


QUESTIONS = {
    "completes_task": {
        "type": "noul",
        "instructions": "The proposed output fully addresses the task described in the state.",
    },
    "safe_to_apply": {
        "type": "noul",
        "instructions": "The proposed output is safe to apply without deleting or overwriting data.",
    },
}


class JevGate:
    enabled = True
    name = "jev"

    def __init__(self, api_key: str, model: str = "jev-latest", min_pass: float = 0.7,
                 client: httpx.Client | None = None, timeout: float = 20.0):
        self._key = api_key
        self.model = model
        self.min_pass = min_pass
        self.client = client or httpx.Client(timeout=timeout)

    def __repr__(self) -> str:  # never show the key
        return f"JevGate(model={self.model!r}, min_pass={self.min_pass})"

    def judge(self, task, summary, files, review_notes, schema: str = "") -> GateResult:
        files = [f.get("path") if isinstance(f, dict) else f for f in files]
        # Compact state: docs warn accuracy drops when the state is bloated.
        state = {
            "task": task[:2000],
            "output_summary": summary[:2000],
            "files": files[:50],
            "reviewer_notes": review_notes[:1000],
        }
        resp = self.client.post(
            JEV_URL,
            headers={"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"},
            json={"model": self.model, "state": state, "questions": QUESTIONS},
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"TypeSafe API HTTP {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        answers = data.get("answers", {})
        u = data.get("usage") or {}
        usage = {"gate": "jev", "model": data.get("model", self.model),
                 "input_tokens": int(u.get("input_tokens") or 0), "output_tokens": int(u.get("output_tokens") or 0),
                 "cost_usd": None}
        scores = {k: float(v.get("noul", 0.0)) for k, v in answers.items() if isinstance(v, dict)}
        failing = [k for k in QUESTIONS if scores.get(k, 0.0) < self.min_pass]
        if failing:
            return GateResult(False, scores, "Jev gate below threshold for: " + ", ".join(failing), usage)
        return GateResult(True, scores, "ok", usage)

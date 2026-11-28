"""LLM access through LiteLLM (any provider), plus a deterministic fake for tests/demos."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from typing import Protocol


class LLM(Protocol):
    model: str

    def complete(self, system: str, user: str) -> str: ...


class LiteLLMClient:
    def __init__(self, model: str, temperature: float = 0.2):
        self.model = model
        self.temperature = temperature

    def complete(self, system: str, user: str) -> str:
        import litellm  # imported lazily: heavy import

        kwargs = {}
        if self.model.startswith("ollama/") and os.environ.get("OLLAMA_BASE_URL"):
            kwargs["api_base"] = os.environ["OLLAMA_BASE_URL"]
        resp = litellm.completion(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=self.temperature,
            **kwargs,
        )
        return resp.choices[0].message.content or ""


class FakeLLM:
    """Scripted LLM. `responder(role, system, user) -> str` decides the reply."""

    def __init__(self, model: str, role: str, responder: Callable[[str, str, str], str]):
        self.model = model
        self.role = role
        self.responder = responder
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        return self.responder(self.role, system, user)


def default_fake_responder(role: str, system: str, user: str) -> str:
    """Demo behaviour without API keys: the lead routes by keywords, authors write a small artifact,
    reviewers approve. Good enough to see the whole graph run end to end."""
    if role == "lead":
        task = user.lower()
        agent = "sql_dbt"
        for key, name in [("airflow", "orchestration"), ("dagster", "orchestration"), ("terraform", "cloud_infra"),
                          ("teste", "data_quality"), ("test", "data_quality"), ("quality", "data_quality"),
                          ("doc", "docs"), ("readme", "docs"), ("etl", "etl"), ("ingest", "etl")]:
            if key in task:
                agent = name
                break
        return json.dumps({"plan": "mock plan", "assignments": [{"agent": agent, "task": user[-400:]}]})
    if role.startswith("reviewer"):
        return json.dumps({"verdict": "approve", "blocking_issues": [], "notes": "mock review"})
    return json.dumps({
        "summary": f"mock output from {role}",
        "files": [{"path": f"mock/{role}/example.sql", "content": "select 1 as id\n"}],
        "commands": [],
    })


def parse_json(text: str) -> dict:
    """Extract the first JSON object from a model reply (handles ```json fences and chatter)."""
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidates = [fence.group(1)] if fence else []
    start = text.find("{")
    if start != -1:
        depth = 0
        for i, ch in enumerate(text[start:], start):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidates.append(text[start : i + 1])
                    break
    for c in candidates:
        try:
            obj = json.loads(c)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    raise ValueError("model reply did not contain a JSON object")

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


RETRYABLE_HINTS = ("rate", "429", "503", "overload", "unavailable", "not found", "404", "quota", "timeout",
                   "timed out", "resource_exhausted")


class LiteLLMClient:
    """Calls `model`, then each fallback (same vendor) on rate-limit/unavailable errors.
    After each call `last_usage` holds {model, input_tokens, output_tokens, cost_usd}."""

    def __init__(self, model: str, temperature: float = 0.2, fallbacks: list[str] | None = None,
                 max_tokens: int | None = None):
        self.model = model
        self.temperature = temperature
        self.fallbacks = [f for f in (fallbacks or []) if f and f != model]
        self.max_tokens = max_tokens
        self.last_usage: dict | None = None

    def complete(self, system: str, user: str) -> str:
        import litellm  # imported lazily: heavy import

        # newer models (e.g. Gemini 3.5, Claude 5.5) reject `temperature`; drop unsupported params
        litellm.drop_params = True
        errors = []
        self.last_usage = None
        for model in [self.model, *self.fallbacks]:
            kwargs = {}
            if model.startswith("ollama/") and os.environ.get("OLLAMA_BASE_URL"):
                kwargs["api_base"] = os.environ["OLLAMA_BASE_URL"]
            if self.max_tokens:
                kwargs["max_tokens"] = self.max_tokens
            # fall through to the next (older) model right away on 429/503: no SDK-level retries
            kwargs["num_retries"] = 0
            kwargs["timeout"] = float(os.environ.get("DE_TEAM_LLM_TIMEOUT", "180"))
            try:
                resp = litellm.completion(
                    model=model,
                    messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                    temperature=self.temperature,
                    **kwargs,
                )
            except Exception as e:  # noqa: BLE001 - provider errors vary; decide by message
                msg = str(e).lower()
                code = next((c for c in ("429", "503", "500", "404", "401", "timeout") if c in msg), "")
                errors.append(f"{model}: {type(e).__name__}{' ' + code if code else ''}")
                if any(h in msg for h in RETRYABLE_HINTS) and model != ([self.model, *self.fallbacks])[-1]:
                    continue
                # every model failed: still leave a record of what was tried (logged at $0)
                self.last_usage = {"model": None, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0,
                                   "tried": errors, "error": f"{type(e).__name__}: {str(e)[:160]}"}
                raise
            self.last_usage = usage_from_response(resp, model)
            if errors:
                self.last_usage["tried"] = errors  # failed attempts before the model that served
            return resp.choices[0].message.content or ""
        raise RuntimeError("all models failed: " + "; ".join(errors))


def usage_from_response(resp, model: str) -> dict:
    u = getattr(resp, "usage", None)
    tin = int(getattr(u, "prompt_tokens", 0) or 0) if u else 0
    tout = int(getattr(u, "completion_tokens", 0) or 0) if u else 0
    cost = None
    try:
        import litellm

        cost = float(litellm.completion_cost(completion_response=resp))
    except Exception:  # noqa: BLE001 - unknown price for this model
        cost = None
    out = {"model": model, "input_tokens": tin, "output_tokens": tout, "cost_usd": cost}
    if gemini_free_tier() and model.startswith("gemini/"):
        out["list_cost_usd"], out["cost_usd"] = cost, 0.0  # key without billing: Google cannot charge
    return out


def gemini_free_tier() -> bool:
    return os.environ.get("GEMINI_FREE_TIER", "0").lower() in ("1", "true", "yes")


class FakeLLM:
    """Scripted LLM. `responder(role, system, user) -> str` decides the reply."""

    def __init__(self, model: str, role: str, responder: Callable[[str, str, str], str]):
        self.model = model
        self.role = role
        self.responder = responder
        self.calls: list[tuple[str, str]] = []
        self.last_usage: dict | None = None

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

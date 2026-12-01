"""Append-only token/cost log: <workspace>/runs/costs.jsonl (one JSON object per model or gate call)."""

from __future__ import annotations

import json
import time
from pathlib import Path


class CostLog:
    def __init__(self, path: str | Path | None):
        self.path = Path(path) if path else None

    def record(self, run_id: str, role: str, kind: str, usage: dict) -> dict:
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "run_id": run_id, "role": role, "kind": kind,
                 **{k: usage.get(k) for k in ("model", "gate", "input_tokens", "output_tokens", "cost_usd",
                                        "list_cost_usd", "tried", "error", "calibrated")
                    if k in usage}}
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        return entry


def summarize(entries: list[dict]) -> dict:
    tot_in = sum(int(e.get("input_tokens") or 0) for e in entries)
    tot_out = sum(int(e.get("output_tokens") or 0) for e in entries)
    known = [e["cost_usd"] for e in entries if e.get("cost_usd") is not None]
    return {"calls": len(entries), "input_tokens": tot_in, "output_tokens": tot_out,
            "cost_usd_known": round(sum(known), 6), "calls_without_price": len(entries) - len(known)}


class BudgetExceeded(RuntimeError):
    """Raised before a call whose projected cost would push total spend over the cap."""


class Budget:
    """Hard spend cap in USD. Projection = spent so far + worst-case cost of the next call
    (estimated prompt tokens + the call's max output tokens at list price)."""

    def __init__(self, cap_usd: float | None):
        self.cap = cap_usd
        self.spent = 0.0

    @staticmethod
    def estimate(model: str, prompt_chars: int, max_out: int) -> float:
        from .llm import gemini_free_tier

        if gemini_free_tier() and model.startswith("gemini/"):
            return 0.0
        try:
            import litellm

            pin, pout = litellm.cost_per_token(model=model, prompt_tokens=max(1, prompt_chars // 3),
                                               completion_tokens=max_out)
            return float(pin + pout)
        except Exception:  # noqa: BLE001 - unknown price: assume an expensive model
            return (prompt_chars // 3) * 5e-6 + max_out * 25e-6

    def check(self, model: str, prompt_chars: int, max_out: int) -> float:
        est = self.estimate(model, prompt_chars, max_out)
        if self.cap is not None and self.spent + est > self.cap:
            raise BudgetExceeded(f"projected spend ${self.spent + est:.4f} would exceed cap ${self.cap:.2f} "
                                 f"(spent ${self.spent:.4f}, next call {model} up to ${est:.4f})")
        return est

    def add(self, cost: float | None, fallback_estimate: float) -> None:
        self.spent += cost if cost is not None else fallback_estimate


class BudgetedLLM:
    def __init__(self, inner, budget: Budget):
        self.inner = inner
        self.budget = budget
        self.model = inner.model
        self.last_usage = None

    def complete(self, system: str, user: str) -> str:
        max_out = getattr(self.inner, "max_tokens", None) or 4000
        # worst case over the whole fallback chain: a free Gemini call may end up served by paid Claude
        chain = [self.model, *(getattr(self.inner, "fallbacks", None) or [])]
        n = len(system) + len(user)
        worst = max(chain, key=lambda m: Budget.estimate(m, n, max_out))
        est = self.budget.check(worst, n, max_out)
        try:
            return self.inner.complete(system, user)
        finally:
            self.last_usage = getattr(self.inner, "last_usage", None)
            if self.last_usage:
                self.budget.add(self.last_usage.get("cost_usd"), est)

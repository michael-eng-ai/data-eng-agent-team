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
                 **{k: usage.get(k) for k in ("model", "gate", "input_tokens", "output_tokens", "cost_usd")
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

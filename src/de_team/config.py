"""Load config/agents.yaml and enforce the cross-provider review rule."""

from __future__ import annotations

import os
import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

_VAR = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")

# provider family -> env var holding its key (None = no key needed)
PROVIDER_KEYS = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "ollama": None,
}


class ConfigError(ValueError):
    """Raised when agents.yaml is invalid or violates the cross-provider rule."""


def interpolate(value: str) -> str:
    def repl(m: re.Match) -> str:
        env = os.environ.get(m.group(1))
        return env if env else (m.group(2) or "")

    return _VAR.sub(repl, value)


def provider_route(model: str) -> str:
    """The API you call (which key is needed): 'openrouter' for openrouter/anthropic/claude..."""
    return model.split("/", 1)[0].lower() if "/" in model else "openai"


def provider_family(model: str) -> str:
    """The vendor that trained the model. openrouter/anthropic/x -> anthropic; ollama/x -> ollama:x."""
    parts = model.lower().split("/")
    if len(parts) == 1:
        return "openai"
    if parts[0] == "openrouter" and len(parts) >= 3:
        vendor = parts[1]
        return {"google": "gemini"}.get(vendor, vendor)
    if parts[0] == "ollama":
        # local models: family is the model line (llama, qwen, ...)
        return "ollama:" + re.split(r"[:\-.\d]", parts[1])[0]
    if parts[0] in ("vertex_ai", "google"):
        return "gemini"
    return parts[0]


class Settings(BaseModel):
    max_rework: int = 2
    temperature: float = 0.2
    require_human_approval_for_destructive: bool = True
    # vendor family -> comma-separated fallback models tried on 429/503/timeout.
    # Writers walk the whole chain (it may cross vendors, e.g. Gemini -> Claude Haiku);
    # reviewers and the lead only use the same-vendor part of it.
    fallbacks: dict[str, str] = Field(default_factory=dict)
    # vendor family of the model that ACTUALLY wrote -> reviewers to use when the configured reviewer
    # is from that same vendor (happens after a cross-vendor writer fallback).
    cross_reviewers: dict[str, str] = Field(default_factory=dict)
    # output caps keep cost predictable (and make the budget projection meaningful)
    max_tokens_lead: int = 6000
    max_tokens_author: int = 16000
    max_tokens_reviewer: int = 3000

    @staticmethod
    def _split(raw: str) -> list[str]:
        return [m.strip() for m in (raw or "").split(",") if m.strip()]

    def fallbacks_for(self, model: str, cross_vendor: bool = False) -> list[str]:
        fam = provider_family(model)
        out = [m for m in self._split(self.fallbacks.get(fam, "")) if m != model]
        return out if cross_vendor else [m for m in out if provider_family(m) == fam]

    def cross_reviewers_for(self, writer_family: str) -> list[str]:
        return [m for m in self._split(self.cross_reviewers.get(writer_family, ""))
                if provider_family(m) != writer_family]


class AgentSpec(BaseModel):
    name: str
    description: str
    model: str
    reviewer: str


class TeamConfig(BaseModel):
    settings: Settings = Field(default_factory=Settings)
    lead_model: str
    agents: dict[str, AgentSpec]

    def providers_in_use(self) -> set[str]:
        models = [self.lead_model] + [m for a in self.agents.values() for m in (a.model, a.reviewer)]
        return {provider_route(m) for m in models}


def _walk(obj):
    if isinstance(obj, str):
        return interpolate(obj)
    if isinstance(obj, dict):
        return {k: _walk(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_walk(v) for v in obj]
    return obj


def validate_cross_provider(cfg: TeamConfig) -> None:
    errors = []
    for a in cfg.agents.values():
        if provider_family(a.model) == provider_family(a.reviewer):
            errors.append(
                f"agent '{a.name}': author '{a.model}' and reviewer '{a.reviewer}' are both "
                f"'{provider_family(a.model)}'. The reviewer must use a different provider."
            )
    if errors:
        raise ConfigError("Cross-provider review rule violated:\n  - " + "\n  - ".join(errors))


def missing_keys(cfg: TeamConfig) -> list[str]:
    out = []
    for p in sorted(cfg.providers_in_use()):
        env = PROVIDER_KEYS.get(p)
        if env and not os.environ.get(env):
            out.append(env)
    return out


def load_config(path: str | Path = "config/agents.yaml", check_keys: bool = False) -> TeamConfig:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    raw = _walk(raw)
    agents_raw = raw.get("agents") or {}
    if not agents_raw:
        raise ConfigError("agents.yaml has no agents")
    agents = {}
    for name, spec in agents_raw.items():
        if not spec.get("model") or not spec.get("reviewer"):
            raise ConfigError(f"agent '{name}' needs both 'model' and 'reviewer'")
        agents[name] = AgentSpec(name=name, **spec)
    lead = (raw.get("lead") or {}).get("model")
    if not lead:
        raise ConfigError("agents.yaml needs lead.model")
    cfg = TeamConfig(settings=Settings(**(raw.get("settings") or {})), lead_model=lead, agents=agents)
    validate_cross_provider(cfg)
    if check_keys:
        miss = missing_keys(cfg)
        if miss:
            raise ConfigError(
                "Missing API keys for providers used in agents.yaml: " + ", ".join(miss)
                + ". Add them to .env or point those agents to providers you have."
            )
    return cfg

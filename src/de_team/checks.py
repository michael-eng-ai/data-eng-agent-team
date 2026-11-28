"""Deterministic checks that run before any model review. Ground truth beats opinions."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

import sqlglot
import yaml

from .tools.sql import looks_destructive

DESTRUCTIVE_SHELL = re.compile(
    r"(\brm\s+-rf\b|\bterraform\s+(apply|destroy)\b|\bdbt\s+(run|build|seed|snapshot)\b|\bkubectl\s+delete\b|"
    r"\bgsutil\s+rm\b|\baws\s+s3\s+rm\b|\bbq\s+rm\b|\bdrop\s+(table|schema|database)\b|\btruncate\b)",
    re.IGNORECASE,
)
JINJA = re.compile(r"{{.*?}}|{%.*?%}", re.DOTALL)
SECRET = re.compile(r"(sk-[A-Za-z0-9_\-]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
                    r"(?i:api[_-]?key|password|secret)\s*[:=]\s*['\"][^'\"$]{8,}['\"])")


@dataclass
class CheckReport:
    ok: bool = True
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    destructive: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"ok": self.ok, "errors": self.errors, "warnings": self.warnings, "destructive": self.destructive}


def _strip_jinja(sql: str) -> str:
    # dbt models: replace {{ ref('x') }} with an identifier so sqlglot can parse the rest.
    return JINJA.sub(lambda m: "dbt_ref" if m.group(0).startswith("{{") else "", sql)


def check_artifacts(files: list[dict], commands: list[str]) -> CheckReport:
    r = CheckReport()
    if not files and not commands:
        r.errors.append("no files or commands were produced")
    for f in files:
        path, content = str(f.get("path", "")), str(f.get("content", ""))
        if not path or path.startswith("/") or ".." in path.split("/"):
            r.errors.append(f"invalid path {path!r} (must be relative, no '..')")
            continue
        if SECRET.search(content):
            r.errors.append(f"{path}: looks like a hard-coded secret; read it from env vars instead")
        low = path.lower()
        try:
            if low.endswith(".py"):
                ast.parse(content, filename=path)
            elif low.endswith((".yml", ".yaml")):
                yaml.safe_load(content)
            elif low.endswith(".sql"):
                sql = _strip_jinja(content)
                if sql.strip():
                    sqlglot.parse(sql, read="duckdb")
                if looks_destructive(sql):
                    r.destructive.append(f"{path}: contains DDL/DML that changes data")
            elif low.endswith(".json"):
                import json

                json.loads(content)
        except SyntaxError as e:
            r.errors.append(f"{path}: Python syntax error line {e.lineno}: {e.msg}")
        except yaml.YAMLError as e:
            r.errors.append(f"{path}: invalid YAML: {e}")
        except sqlglot.errors.ParseError as e:
            r.warnings.append(f"{path}: sqlglot could not parse (may be dialect-specific): {str(e)[:200]}")
        except ValueError as e:
            r.errors.append(f"{path}: invalid JSON: {e}")
    for c in commands:
        if DESTRUCTIVE_SHELL.search(c):
            r.destructive.append(f"command: {c}")
    r.ok = not r.errors
    return r

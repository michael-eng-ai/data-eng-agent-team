"""dbt wrapper: read-only subcommands run freely; anything that builds tables needs approval."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

SAFE = {"parse", "compile", "ls", "list", "debug", "deps", "docs"}
NEEDS_APPROVAL = {"run", "build", "seed", "snapshot", "test", "run-operation"}


class DbtNotAvailable(RuntimeError):
    pass


def dbt_available() -> bool:
    return shutil.which("dbt") is not None


def run_dbt(args: list[str], project_dir: str | Path, approved: bool = False, timeout: int = 600):
    if not args:
        raise ValueError("missing dbt subcommand")
    sub = args[0]
    if sub not in SAFE | NEEDS_APPROVAL:
        raise PermissionError(f"dbt {sub} is not allowed")
    if sub in NEEDS_APPROVAL and not approved:
        raise PermissionError(f"dbt {sub} writes to the warehouse and needs human approval")
    if not dbt_available():
        raise DbtNotAvailable("dbt is not installed (uv sync --extra dbt)")
    return subprocess.run(["dbt", *args, "--project-dir", str(project_dir)], capture_output=True, text=True,
                          timeout=timeout)

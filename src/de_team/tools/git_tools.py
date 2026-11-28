"""Git inside the workspace only: commits go to an agents/* branch, never main, never pushed."""

from __future__ import annotations

import subprocess
from pathlib import Path

PROTECTED = {"main", "master", "develop", "production", "prod"}


def _git(root: Path, *args: str) -> str:
    p = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {p.stderr.strip()}")
    return p.stdout.strip()


def commit_on_branch(root: str | Path, branch: str, message: str, paths: list[str]) -> str:
    root = Path(root)
    if branch in PROTECTED or not branch.startswith("agents/"):
        raise PermissionError(f"agents may only commit to agents/* branches, not {branch!r}")
    if not (root / ".git").exists():
        _git(root, "init", "-q", "-b", "main")
        _git(root, "config", "user.email", "agents@de-team.local")
        _git(root, "config", "user.name", "de-team agents")
        _git(root, "commit", "-q", "--allow-empty", "-m", "workspace init")
    existing = _git(root, "branch", "--list", branch)
    _git(root, "checkout", "-q", branch) if existing else _git(root, "checkout", "-q", "-b", branch)
    if paths:
        _git(root, "add", "--", *paths)
    _git(root, "commit", "-q", "--allow-empty", "-m", message)
    return _git(root, "rev-parse", "--short", "HEAD")

"""Run Python snippets in a subprocess with a timeout, scrubbed env and resource limits.

This is a light sandbox. Real isolation comes from running the team inside the Docker container
(non-root user, no secrets mounted into the workspace). Do not point it at production credentials.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass

SAFE_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "PYTHONPATH", "HOME", "TMPDIR")


@dataclass
class RunResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


def _limits():  # pragma: no cover - runs in the child
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
        resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))
        resource.setrlimit(resource.RLIMIT_FSIZE, (50 << 20, 50 << 20))
    except Exception:
        pass


def run_python(code: str, cwd: str, timeout: float = 20.0) -> RunResult:
    env = {k: v for k, v in os.environ.items() if k in SAFE_ENV_KEYS}  # no API keys leak in
    with tempfile.NamedTemporaryFile("w", suffix=".py", dir=cwd, delete=False) as f:
        f.write(code)
        script = f.name
    try:
        p = subprocess.run([sys.executable, "-I", script], cwd=cwd, env=env, capture_output=True, text=True,
                           timeout=timeout, preexec_fn=_limits if os.name == "posix" else None)
        return RunResult(p.returncode, p.stdout[-20000:], p.stderr[-20000:])
    except subprocess.TimeoutExpired as e:
        return RunResult(-1, (e.stdout or "")[-2000:] if isinstance(e.stdout, str) else "", "timeout", True)
    finally:
        os.unlink(script)

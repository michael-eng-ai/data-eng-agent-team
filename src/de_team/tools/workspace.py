"""File access confined to the workspace directory."""

from __future__ import annotations

from pathlib import Path


class WorkspaceError(PermissionError):
    pass


class Workspace:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def resolve(self, rel: str) -> Path:
        if not rel or Path(rel).is_absolute():
            raise WorkspaceError(f"path must be relative to the workspace: {rel!r}")
        p = (self.root / rel).resolve()
        if p != self.root and self.root not in p.parents:
            raise WorkspaceError(f"path escapes the workspace: {rel!r}")
        if ".git" in p.relative_to(self.root).parts:
            raise WorkspaceError("writing inside .git is not allowed")
        return p

    def write(self, rel: str, content: str) -> Path:
        p = self.resolve(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def read(self, rel: str, limit: int = 200_000) -> str:
        return self.resolve(rel).read_text(encoding="utf-8")[:limit]

    def list(self, max_items: int = 300) -> list[str]:
        out = []
        for p in sorted(self.root.rglob("*")):
            if ".git" in p.parts or not p.is_file():
                continue
            out.append(str(p.relative_to(self.root)))
            if len(out) >= max_items:
                break
        return out

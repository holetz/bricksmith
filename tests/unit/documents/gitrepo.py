"""A throwaway git repository for document tests: write files, commit, read shas."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

_IDENTITY = ["-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false"]


class Repo:
    """A repository under ``root`` with a ``main`` branch."""

    def __init__(self, root: Path) -> None:
        """Initialize the repository."""
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> str:
        """Run git in the repository and return its stdout."""
        done = subprocess.run(
            ["git", *_IDENTITY, "-C", str(self.root), *args], capture_output=True, check=True, text=True
        )
        return done.stdout.strip()

    def write(self, relative: str, text: str) -> Path:
        """Write a file (parents created)."""
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def commit(self, message: str = "change") -> str:
        """Stage everything, commit and return the new sha."""
        self.git("add", "-A")
        self.git("commit", "-q", "--no-verify", "-m", message)
        return self.git("rev-parse", "HEAD")


def document(sources: list[str], *, status: str = "issued", version: str = "1.0", body: str = "Text.\n") -> str:
    """Return a document with the given citations as sources."""
    listed = ", ".join(f'"{s}"' for s in sources)
    return f'+++\nversion = "{version}"\nstatus = "{status}"\nowner = "team"\nsources = [{listed}]\n+++\n{body}'

"""Check citations ``path@sha:lines`` against the git history of the repository holding the documents.

A citation passes when its commit exists, the file exists at that commit, the line range fits the file there, and
the file's blob at the target revision (``HEAD`` by default) is the same blob: any change after the sha, deletion
included, rejects it. Only committed history is read, never the working tree.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.documents.model import Finding
from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from bricksmith.documents.model import Citation, Document


class Git:
    """A thin read-only ``git -C <root>`` runner with per-object memoization."""

    def __init__(self, root: Path | str, runner: Callable[[list[str]], tuple[int, bytes]] | None = None) -> None:
        """Bind the repository root; ``runner`` replaces the subprocess call (exit code, stdout)."""
        self.root = Path(root)
        self._runner = runner or self._subprocess
        self._cache: dict[tuple[str, ...], tuple[int, bytes]] = {}

    def _subprocess(self, args: list[str]) -> tuple[int, bytes]:
        executable = shutil.which("git")
        if executable is None:
            msg = "git is not on PATH: checking citations needs the git executable"
            raise ConfigError(msg)
        done = subprocess.run([executable, "-C", str(self.root), *args], capture_output=True, check=False)  # noqa: S603
        return done.returncode, done.stdout

    def run(self, *args: str) -> tuple[int, bytes]:
        """Run ``git <args>`` once per distinct argument list."""
        if args not in self._cache:
            self._cache[args] = self._runner(list(args))
        return self._cache[args]

    def commit(self, revision: str) -> str | None:
        """Return the full commit sha ``revision`` names, or ``None``."""
        code, out = self.run("rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}")
        return out.decode().strip() if code == 0 else None

    def blob(self, commit: str, path: str) -> str | None:
        """Return the blob id of ``path`` at ``commit``, or ``None`` when it does not exist there."""
        code, out = self.run("rev-parse", "--verify", "--quiet", f"{commit}:{path}")
        return out.decode().strip() if code == 0 else None

    def line_count(self, blob: str) -> int:
        """Return the number of lines of a blob (a final line without a newline counts)."""
        _, out = self.run("cat-file", "blob", blob)
        return len(out.splitlines())

    def top_level(self) -> Path:
        """Return the repository's top-level directory."""
        code, out = self.run("rev-parse", "--show-toplevel")
        if code != 0:
            msg = f"{self.root} is not inside a git repository"
            raise ConfigError(msg)
        return Path(out.decode().strip())


def check_citation(git: Git, citation: Citation, *, target: str, document: str = "") -> Finding | None:
    """Return the finding that rejects ``citation`` at ``target`` (a resolved commit), or ``None`` when it holds."""
    text = str(citation)
    commit = git.commit(citation.sha)
    if commit is None:
        return Finding(document, "unknown-revision", text, f"{citation.sha} is not a commit of this repository")
    cited = git.blob(commit, citation.path)
    if cited is None:
        return Finding(document, "missing-file", text, f"{citation.path} does not exist at {citation.sha}")
    lines = git.line_count(cited)
    if citation.end > lines:
        return Finding(document, "line-range", text, f"{citation.path} has {lines} lines at {citation.sha}")
    if git.blob(target, citation.path) != cited:
        return Finding(document, "changed", text, f"{citation.path} changed after {citation.sha}")
    return None


def check_documents(git: Git, documents: Iterable[Document], *, revision: str = "HEAD") -> list[Finding]:
    """Return every front-matter finding plus every rejected citation, in document order."""
    target = git.commit(revision)
    if target is None:
        msg = f"revision {revision!r} is not a commit of {git.root}"
        raise ConfigError(msg)
    findings: list[Finding] = []
    for document in documents:
        findings.extend(document.findings)
        for citation in document.citations:
            finding = check_citation(git, citation, target=target, document=document.path.as_posix())
            if finding is not None:
                findings.append(finding)
    return findings

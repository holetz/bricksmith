"""List the documents whose cited files changed between two revisions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Iterable

    from bricksmith.documents.citations import Git
    from bricksmith.documents.model import Citation, Document


@dataclass(frozen=True)
class Affected:
    """One document and the citations whose file changed in the diff."""

    document: str
    citations: tuple[Citation, ...]


def changed_paths(git: Git, base: str, head: str = "HEAD") -> set[str]:
    """Return the repository paths that differ between the merge base of ``base`` and ``head``, and ``head``."""
    code, out = git.run("diff", "--name-only", "--no-renames", "-z", f"{base}...{head}")
    if code != 0:
        msg = f"cannot diff {base}...{head} in {git.root}"
        raise ConfigError(msg)
    return {name for name in out.decode().split("\0") if name}


def affected(git: Git, documents: Iterable[Document], base: str, head: str = "HEAD") -> list[Affected]:
    """Return, in document order, every document citing a file changed between ``base`` and ``head``."""
    changed = changed_paths(git, base, head)
    result: list[Affected] = []
    for document in documents:
        hits = tuple(c for c in document.citations if c.path in changed)
        if hits:
            result.append(Affected(document.path.as_posix(), hits))
    return result

"""Documents affected by a diff, on a real temporary git history."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.documents import parse_document
from bricksmith.documents.affected import affected, changed_paths
from bricksmith.documents.citations import Git
from bricksmith.errors import ConfigError
from tests.unit.documents.gitrepo import Repo, document

if TYPE_CHECKING:
    from pathlib import Path


def test_lists_only_documents_citing_changed_files(tmp_path: Path) -> None:
    repo = Repo(tmp_path / "repo")
    repo.write("src/a.py", "a = 1\n")
    repo.write("src/b.py", "b = 1\n")
    base = repo.commit()
    first = repo.write("docs/a.md", document([f"src/a.py@{base}:1"]))
    second = repo.write("docs/b.md", document([f"src/b.py@{base}:1"], body=f"Also `src/a.py@{base[:7]}:1`.\n"))
    third = repo.write("docs/c.md", document([f"src/b.py@{base}:1"]))
    repo.commit()
    repo.git("switch", "-q", "-c", "feature")
    repo.write("src/a.py", "a = 2\n")
    repo.write("src/new.py", "")
    repo.commit()
    git = Git(repo.root)
    assert changed_paths(git, "main") == {"src/a.py", "src/new.py"}
    found = affected(git, [parse_document(p) for p in (first, second, third)], "main")
    assert [(a.document, [str(c) for c in a.citations]) for a in found] == [
        (first.as_posix(), [f"src/a.py@{base}:1"]),
        (second.as_posix(), [f"src/a.py@{base[:7]}:1"]),
    ]


def test_changes_on_the_base_after_the_fork_do_not_count(tmp_path: Path) -> None:
    repo = Repo(tmp_path / "repo")
    repo.write("src/a.py", "a = 1\n")
    base = repo.commit()
    path = repo.write("docs/a.md", document([f"src/a.py@{base}:1"]))
    repo.commit()
    repo.git("switch", "-q", "-c", "feature")
    repo.write("notes.txt", "x\n")
    repo.commit()
    repo.git("switch", "-q", "main")
    repo.write("src/a.py", "a = 3\n")
    repo.commit()
    assert affected(Git(repo.root), [parse_document(path)], "main", "feature") == []


def test_unknown_base_is_a_config_error(tmp_path: Path) -> None:
    repo = Repo(tmp_path / "repo")
    repo.write("a.txt", "")
    repo.commit()
    with pytest.raises(ConfigError, match="cannot diff"):
        changed_paths(Git(repo.root), "nope")

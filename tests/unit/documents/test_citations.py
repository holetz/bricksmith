"""Citations ``path@sha:lines`` checked against a real temporary git history."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from bricksmith.documents import parse_document
from bricksmith.documents.citations import Git, check_documents
from bricksmith.errors import ConfigError
from tests.unit.documents.gitrepo import Repo, document

if TYPE_CHECKING:
    from pathlib import Path

CODE = "".join(f"line {n}\n" for n in range(1, 11))


@pytest.fixture
def citations_repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path / "repo")


def _check(
    citations_repo: Repo, sources: list[str], body: str = "Text.\n", revision: str = "HEAD"
) -> list[tuple[str, str]]:
    path = citations_repo.write("docs/guide.md", document(sources, body=body))
    return [
        (f.code, f.subject)
        for f in check_documents(Git(citations_repo.root), [parse_document(path)], revision=revision)
    ]


def test_unchanged_file_passes_with_short_and_full_sha(citations_repo: Repo) -> None:
    citations_repo.write("src/job.py", CODE)
    sha = citations_repo.commit()
    citations_repo.write("src/other.py", "x = 1\n")
    citations_repo.commit()
    assert _check(citations_repo, [f"src/job.py@{sha[:7]}:2-5", f"src/job.py@{sha}:10"]) == []


def test_file_changed_after_the_sha_is_rejected(citations_repo: Repo) -> None:
    citations_repo.write("src/job.py", CODE)
    sha = citations_repo.commit()
    citations_repo.write("src/job.py", CODE + "line 11\n")
    citations_repo.commit()
    assert _check(citations_repo, [f"src/job.py@{sha[:8]}:1-3"]) == [("changed", f"src/job.py@{sha[:8]}:1-3")]


def test_deleted_file_is_rejected_as_changed(citations_repo: Repo) -> None:
    citations_repo.write("src/job.py", CODE)
    sha = citations_repo.commit()
    (citations_repo.root / "src/job.py").unlink()
    citations_repo.write("src/keep.py", "")
    citations_repo.commit()
    assert [code for code, _ in _check(citations_repo, [f"src/job.py@{sha}:1"])] == ["changed"]


def test_unknown_sha_missing_file_and_line_range(citations_repo: Repo) -> None:
    citations_repo.write("src/job.py", CODE)
    sha = citations_repo.commit()
    found = _check(citations_repo, ["src/job.py@deadbee:1", f"src/none.py@{sha}:1", f"src/job.py@{sha}:9-11"])
    assert [code for code, _ in found] == ["unknown-revision", "missing-file", "line-range"]


def test_inline_citations_are_checked_and_front_matter_findings_kept(citations_repo: Repo) -> None:
    citations_repo.write("src/job.py", CODE)
    sha = citations_repo.commit()
    citations_repo.write("src/job.py", CODE.replace("line 3", "line three"))
    citations_repo.commit()
    path = citations_repo.write("docs/draft.md", document([], status="final", body=f"Look at `src/job.py@{sha}:3`.\n"))
    findings = check_documents(Git(citations_repo.root), [parse_document(path)])
    assert [f.code for f in findings] == ["status", "changed"]
    assert all(f.document == path.as_posix() for f in findings)


def test_working_tree_edits_do_not_count_until_committed(citations_repo: Repo) -> None:
    citations_repo.write("src/job.py", CODE)
    sha = citations_repo.commit()
    citations_repo.write("src/job.py", "edited\n")
    assert _check(citations_repo, [f"src/job.py@{sha}:1"]) == []


def test_target_revision_can_be_named(citations_repo: Repo) -> None:
    citations_repo.write("src/job.py", CODE)
    first = citations_repo.commit()
    citations_repo.write("src/job.py", CODE + "more\n")
    citations_repo.commit()
    assert _check(citations_repo, [f"src/job.py@{first}:1"], revision=first) == []
    with pytest.raises(ConfigError, match="not a commit"):
        _check(citations_repo, [f"src/job.py@{first}:1"], revision="no-such-ref")


def test_git_calls_are_memoized(citations_repo: Repo) -> None:
    citations_repo.write("src/job.py", CODE)
    sha = citations_repo.commit()
    calls: list[list[str]] = []

    def counting(args: list[str]) -> tuple[int, bytes]:
        calls.append(args)
        done = subprocess.run(["git", "-C", str(citations_repo.root), *args], capture_output=True, check=False)
        return done.returncode, done.stdout

    git = Git(citations_repo.root, counting)
    path = citations_repo.write("docs/guide.md", document([f"src/job.py@{sha}:1", f"src/job.py@{sha}:2-3"]))
    assert check_documents(git, [parse_document(path)]) == []
    assert len(calls) == len({tuple(c) for c in calls})

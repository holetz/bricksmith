"""The ``documents`` command group end to end on a temporary repository and a temporary volume root."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from bricksmith.cli.groups import GROUPS
from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK, EXIT_USAGE, EXIT_VALIDATION
from tests.unit.documents.gitrepo import Repo, document

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _repo(tmp_path: Path) -> tuple[Repo, str]:
    repo = Repo(tmp_path / "repo")
    repo.write("src/job.py", "one\ntwo\nthree\n")
    sha = repo.commit()
    repo.write("docs/runbook.md", document([f"src/job.py@{sha}:1-2"], version="1.0"))
    repo.write("docs/draft.md", document([], status="draft"))
    repo.commit()
    return repo, sha


def _json(capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    return json.loads(capsys.readouterr().out)


def test_group_is_registered() -> None:
    assert "bricksmith.documents.cli" in GROUPS


def test_check_passes_then_fails_after_the_cited_file_changes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, sha = _repo(tmp_path)
    docs = str(repo.root / "docs")
    assert main(["documents", "check", docs, "--repo", str(repo.root), "--json"]) == EXIT_OK
    assert _json(capsys) == {"documents": 2, "findings": []}

    repo.write("src/job.py", "one\nTWO\nthree\n")
    repo.commit()
    assert main(["documents", "check", docs, "--repo", str(repo.root)]) == EXIT_VALIDATION
    out = capsys.readouterr().out
    assert f"changed src/job.py@{sha}:1-2" in out
    assert "2 document(s) checked, 1 finding(s)" in out


def test_affected_lists_and_optionally_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo, sha = _repo(tmp_path)
    repo.git("switch", "-q", "-c", "feature")
    repo.write("src/job.py", "changed\n")
    repo.commit()
    args = ["documents", "affected", str(repo.root / "docs"), "--repo", str(repo.root), "--base", "main"]
    assert main([*args, "--json"]) == EXIT_OK
    payload = _json(capsys)
    assert payload["affected"] == [
        {"document": (repo.root / "docs/runbook.md").as_posix(), "citations": [f"src/job.py@{sha}:1-2"]}
    ]
    assert main([*args, "--fail"]) == EXIT_VALIDATION
    assert "1 of 2 document(s)" in capsys.readouterr().out


def test_affected_refuses_a_missing_path(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo, _ = _repo(tmp_path)
    code = main(["documents", "affected", str(tmp_path / "none.md"), "--repo", str(repo.root), "--base", "main"])
    assert code == EXIT_USAGE
    assert "no such file" in capsys.readouterr().err


def test_publish_previews_then_applies_once(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo, _ = _repo(tmp_path)
    head = repo.git("rev-parse", "HEAD")
    volumes = tmp_path / "volumes"
    base = [
        "documents",
        "publish",
        str(repo.root / "docs/runbook.md"),
        "--repo",
        str(repo.root),
        "--volume",
        "cat.sch.vol",
        "--volumes-root",
        str(volumes),
    ]
    assert main(base) == EXIT_OK
    assert "would publish" in capsys.readouterr().out
    assert not volumes.exists()

    assert main([*base, "--apply", "--json"]) == EXIT_OK
    payload = _json(capsys)
    assert (payload["action"], payload["applied"]) == ("write", True)
    manifest = json.loads((volumes / "cat/sch/vol/documents/runbook/1.0/manifest.json").read_text(encoding="utf-8"))
    assert manifest["revision"] == head

    assert main([*base, "--apply"]) == EXIT_OK
    assert "unchanged" in capsys.readouterr().out

    repo.write("docs/runbook.md", (repo.root / "docs/runbook.md").read_text(encoding="utf-8") + "More.\n")
    assert main([*base, "--apply"]) == EXIT_VALIDATION
    assert "already published with different content" in capsys.readouterr().out


def test_publish_refuses_a_draft(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo, _ = _repo(tmp_path)
    args = ["documents", "publish", str(repo.root / "docs/draft.md"), "--repo", str(repo.root)]
    code = main([*args, "--volume", "cat.sch.vol", "--volumes-root", str(tmp_path / "v"), "--apply"])
    assert code == EXIT_VALIDATION
    assert "only an issued document" in capsys.readouterr().out
    assert not (tmp_path / "v").exists()


def test_render_shows_the_analysis_level(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = Repo(tmp_path / "repo")
    head = '+++\nversion = "1.0"\nstatus = "draft"\nowner = "t"\nsources = []\n'
    path = repo.write("a.md", head + '[analysis]\ntype = "cohort"\nstate = "concluded"\nlevel = 1\n+++\nBody\n')
    assert main(["documents", "render", str(path)]) == EXIT_OK
    out = capsys.readouterr().out
    assert "validation level: 1 (exploratory)" in out
    assert "Body" in out
    assert main(["documents", "render", str(tmp_path / "none.md")]) == EXIT_USAGE

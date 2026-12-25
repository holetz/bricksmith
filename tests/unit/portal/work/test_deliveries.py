"""Deliveries, owner, team and target date, over a store written by the project's real ``cq`` launcher."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from bricksmith.portal.work import GitStoreSource, QuenchingCliSource, cli
from bricksmith.portal.work.days import today

if TYPE_CHECKING:
    from collections.abc import Callable

CQ = Path(__file__).parents[4] / ".agents" / "quenching" / "bin" / "cq"
DIRECTORY = {
    "teams": [{"id": "orchard", "name": "Orchard", "members": ["ana"]}],
    "people": [{"id": "ana", "name": "Ana", "email": "a@example.invalid"}],
}


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Callable[..., None]]:
    """A repository with a local origin and a git store, and a ``cq specs`` call on it."""
    monkeypatch.delenv("QUENCHING_CQ", raising=False)
    for name in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{name}_NAME", "t")
        monkeypatch.setenv(f"GIT_{name}_EMAIL", "t@example.invalid")
    repo, origin = tmp_path / "repo", tmp_path / "origin.git"
    for args in (["init", "-q", "--bare", str(origin)], ["init", "-q", str(repo)]):
        subprocess.run(["git", *args], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(origin)], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    (repo / ".agents").mkdir()
    (repo / ".agents" / "quenching.json").write_text(json.dumps({"backend": "git", "specs": DIRECTORY}))

    def run(*args: str, stdin: str = "") -> None:
        done = subprocess.run(
            [sys.executable, str(CQ), "--root", str(repo), "specs", *args],
            input=stdin, capture_output=True, text=True, check=False, env=dict(os.environ),
        )  # fmt: skip
        assert done.returncode == 0, done.stdout + done.stderr

    return repo, run


def _close(run: Callable[..., None], spec: str, outcome: str = "done") -> None:
    run("section", spec, "Problem,Outcome", "--write", stdin="## Problem\n\nBeds dry out.\n\n## Outcome\n\nClosed.\n")
    run("promote", spec, "--outcome", outcome)


def _source(repo: Path) -> QuenchingCliSource:
    return QuenchingCliSource(repo, launcher=[sys.executable, str(CQ)])


def test_a_delivery_is_a_spec_closed_as_done_with_its_creation_day(
    store: tuple[Path, Callable[..., None]], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, run = store
    before = today().isoformat()
    for n, title in enumerate(("Label the trays", "Water the beds", "Graft the pears", "Mulch the paths"), 1):
        run("new", f"s{n}", "--title", title)
    run("tags", "1", "spring")
    _close(run, "1")
    _close(run, "2", "abandoned")
    _close(run, "3")
    found = _source(repo).deliveries("2000-01-01")
    assert (found.unread, found.untold, found.skipped, found.cut) == ("", 0, 0, False)
    after = today().isoformat()  # the run may cross midnight between the two
    assert {d.spec: d.tags for d in found.items} == {"1": ("spring",), "3": ()}
    for delivery in found.items:
        assert delivery.delivered in {before, after}
        assert delivery.created in {before, after}
    assert _source(repo).deliveries("2999-01-01").items == ()
    run("promote", "3", "--to", "plans")  # restored: the archive event stays, the delivery does not
    assert [d.spec for d in _source(repo).deliveries("2000-01-01").items] == ["1"]
    monkeypatch.setattr(cli, "ACTIVITY_LIMIT", 1)
    assert _source(repo).deliveries("2000-01-01").cut


def test_the_owner_team_and_target_come_from_the_launcher_and_the_branch(
    store: tuple[Path, Callable[..., None]],
) -> None:
    repo, run = store
    run("new", "grove", "--title", "Plant the grove", "--level", "epic")
    run("new", "bare", "--title", "Sweep the shed", "--level", "epic")
    run("team", "1", "orchard")
    run("owner", "1", "ana")
    run("target", "1", "2027-02-10")
    run("tags", "1", "spring")
    run("push")
    rows = {s.id: s for s in _source(repo).specs()}
    assert (rows["1"].team, rows["2"].team) == ("orchard", None)
    assert (rows["1"].tags, rows["1"].assignee) == (("spring",), "ana")
    assert (rows["2"].tags, rows["2"].assignee) == ((), None)
    assert (_source(repo).spec("1").summary.owner, _source(repo).spec("2").summary.owner) == ("ana", None)

    branch = GitStoreSource(repo)
    written = {s.id: (s.owner, s.team, s.target) for s in branch.specs()}
    assert written == {"1": ("ana", "orchard", "2027-02-10"), "2": (None, None, None)}
    assert branch.deliveries("2000-01-01").unread == "deliveries are not read without the launcher"


def test_an_epic_reads_its_owner_and_team_with_its_members(store: tuple[Path, Callable[..., None]]) -> None:
    repo, run = store
    run("new", "grove", "--title", "Plant the grove", "--level", "epic")
    run("new", "pears", "--title", "Graft the pears")
    run("link", "add", "1", "2")
    run("team", "1", "orchard")
    run("owner", "1", "ana")
    summary = _source(repo).epic("1").summary
    assert (summary.owner, summary.team) == ("ana", "orchard")

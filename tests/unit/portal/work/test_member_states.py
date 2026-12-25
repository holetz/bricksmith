"""An epic's members in the states the real launcher sends, read through both work sources."""

from __future__ import annotations

import os
import sys
from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING, Any, cast

import pytest

from bricksmith.portal.panel import Partial, PortalContext
from bricksmith.portal.panels.portfolio import Portfolio
from bricksmith.portal.panels.tasks import Tasks
from bricksmith.portal.work import GitStoreSource

from .test_deliveries import _close, _source, store  # noqa: F401 - the fixture over the real launcher

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


@pytest.fixture
def no_provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fake only the network: ``gh`` answers nothing, so the launcher's PR lookup fails."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f"#!{sys.executable}\nraise SystemExit(1)\n")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture
def open_pr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fake only the network: ``gh`` says that the pull request is still open."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    said = '{"state": "OPEN", "headRefName": "plan/2-graft", "headRefOid": "0"}'
    gh.write_text(f"#!{sys.executable}\nprint('{said}')\n")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


def _epic(run: Callable[..., None], *titles: str) -> None:
    """Create epic 1 over one member per title, numbered from 2 and listed in that order."""
    run("new", "grove", "--title", "Plant the grove", "--level", "epic")
    for n, title in enumerate(titles, 2):
        run("new", f"m{n}", "--title", title)
        run("link", "add", "1", str(n))


def _row(work: Any, root: Path) -> tuple[dict[str, Any], dict[str, Any]]:  # noqa: ANN401 - either source
    panel = Portfolio(cast("Any", work), today=lambda: date(2026, 1, 15))
    found = panel.portfolio(PortalContext(root, None), {})  # type: ignore[arg-type]
    return found["rows"][0], found


def test_an_abandoned_member_is_neither_a_next_step_nor_open_on_both_sources(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
) -> None:
    repo, run = store
    _epic(run, "Graft the pears", "Mulch the paths", "Water the beds")
    _close(run, "2", "abandoned")
    _close(run, "3")
    run("push")
    for work in (_source(repo), GitStoreSource(repo)):
        row, found = _row(work, repo)
        assert (row["next"] or {}).get("spec") == "4", type(work).__name__
        counts = row["counts"]
        assert (counts["done"], counts["total"], counts["dropped"], counts["open"]) == (1, 2, 1, 1)
        assert (found["figures"]["done"], found["figures"]["total"]) == (1, 2)
        assert [r["spec"] for r in row["at_risk"]] == []


def test_an_epic_left_with_only_abandoned_and_waiting_specs_says_that_every_open_one_waits(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
) -> None:
    repo, run = store
    _epic(run, "Graft the pears")
    run("new", "m3", "--title", "Press the cider")
    run("link", "add", "1", "3", "--after", "S1")
    _close(run, "2", "abandoned")
    run("push")
    for work in (_source(repo), GitStoreSource(repo)):
        row, _ = _row(work, repo)
        assert (row["next"], row["all_waiting"]) == (None, True), type(work).__name__
        assert (row["counts"]["blocked"], row["counts"]["total"], row["counts"]["dropped"]) == (1, 1, 1)


def test_a_member_whose_pull_request_cannot_be_looked_up_is_never_a_guessed_next_step(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
    no_provider: None,  # noqa: ARG001
) -> None:
    repo, run = store
    _epic(run, "Graft the pears", "Mulch the paths")
    _close(run, "2")
    _close(run, "3")
    run("record", "2", "pr", "--set", "number=7", "--set", "url=https://example.invalid/pr/7")
    row, found = _row(_source(repo), repo)
    assert [m.status for m in _source(repo).epic("1").members] == ["unverified", "done"]
    assert (row["next"], row["next_unread"], row["all_waiting"]) == (None, True, False)
    assert (row["counts"]["unread"], row["counts"]["open"], row["counts"]["done"]) == (1, 0, 1)
    assert (row["health"]["key"], found["figures"]["unread"]) == ("unread", 1)
    assert isinstance(found, Partial)  # asked again, not cached


@pytest.mark.parametrize("counted", ["dropped left in", "dropped left out"])
def test_the_epic_screen_reads_count_an_abandoned_member_apart(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
    counted: str,
) -> None:
    repo, run = store
    _epic(run, "Graft the pears", "Mulch the paths")
    _close(run, "2", "abandoned")
    run("push")
    for work in (_source(repo), GitStoreSource(repo)):
        if counted == "dropped left out":  # what a newer launcher sends in `progress`
            found = work.epic("1")
            sent = replace(found, progress=replace(found.progress, total=1, blocked=0))
            work.epic = lambda _ref, sent=sent: sent  # type: ignore[method-assign]
        found = Tasks(work).epic(PortalContext(repo, None), {"id": "1"})  # type: ignore[arg-type]
        assert [m["kind"] for m in found["members"]] == ["dropped", "open"], type(work).__name__
        assert (found["progress"]["total"], found["progress"]["dropped"], found["progress"]["done"]) == (1, 1, 0)
        assert "S1" not in found["critical_path"]
        assert found["health"]["key"] != "done"


def test_the_launcher_sends_an_unmerged_member_that_the_count_leaves_out_of_done(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
    open_pr: None,  # noqa: ARG001
) -> None:
    repo, run = store
    _epic(run, "Graft the pears", "Mulch the paths")
    _close(run, "2")
    _close(run, "3")
    run("record", "2", "pr", "--set", "number=7", "--set", "url=https://example.invalid/pr/7")
    source = _source(repo)
    assert [m.status for m in source.epic("1").members] == ["unmerged", "done"]
    panel = Portfolio(cast("Any", source), today=lambda: date(2026, 1, 15))
    ctx = PortalContext(repo, None)  # type: ignore[arg-type]
    counts = panel.portfolio(ctx, {})["rows"][0]["counts"]
    assert (counts["done"], counts["total"]) == (1, 2)

"""The ``sessions`` panel over synthetic transcripts: registration, summary, read and configuration."""

from __future__ import annotations

import json
import subprocess
import time
from dataclasses import replace
from pathlib import Path  # noqa: TC003 - used at runtime by the helpers
from typing import Any

import pytest

from bricksmith.errors import ConfigError
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import PortalContext, WrongSetting, check
from bricksmith.portal.panels.sessions import PANEL
from bricksmith.portal.registry import BUILTINS, Registry
from tests.unit.portal.test_portal_sessions_adapters import make_db, transcript, write_claude


def context(project: Path, home: Path, db: Path, **extra: object) -> PortalContext:
    table = {"claude_home": str(home), "opencode_db": str(db), **extra}
    return PortalContext(project.resolve(), replace(PortalConfig(), tables={"sessions": table}))


def test_the_panel_keeps_the_contract_and_is_registered() -> None:
    assert check(PANEL) is None
    assert PANEL.section == "development"
    assert "bricksmith.portal.panels.sessions" in BUILTINS
    assert "sessions" in [p.id for p in Registry.load(plugins=[]).panels]
    assert PANEL.screen is not None
    assert PANEL.screen.is_file()


def test_no_storage_makes_the_panel_unavailable(tmp_path: Path) -> None:
    ctx = context(tmp_path, tmp_path / "nohome", tmp_path / "none.db")
    assert "no Claude Code or OpenCode" in (PANEL.available(ctx) or "")


def test_list_and_summary_over_both_harnesses(tmp_path: Path) -> None:
    project, home, db = tmp_path / "proj", tmp_path / "home", tmp_path / "oc.db"
    project.mkdir()
    write_claude(home, project.resolve(), "c1")
    make_db(db, [("o1", None, str(project.resolve()), "Fresh", 1.5, 1, 1, 0, 0, 0, int(time.time() * 1000), None)])
    ctx = context(project, home, db, opencode_url="http://127.0.0.1:4096")
    assert PANEL.available(ctx) is None
    data = PANEL.list(ctx, {})
    assert {s["harness"] for s in data["sessions"]} == {"claude", "opencode"}
    assert data["counts"] == {"active": 1, "idle": 0, "ended": 1}
    assert data["skipped"] == 0
    assert data["unread"] == []
    json.dumps(data)  # JSON-able
    summary = PANEL.summary(ctx)
    assert summary.state == "running"
    assert "1 active of 2" in summary.text


def test_an_unknown_key_or_bad_active_seconds_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="unknown keys: nope"):
        PANEL.list(context(tmp_path, tmp_path, tmp_path / "x.db", nope=1), {})
    with pytest.raises(ConfigError, match="active_seconds"):
        PANEL.list(context(tmp_path, tmp_path, tmp_path / "x.db", active_seconds=0), {})


@pytest.mark.parametrize("url", ["HTTP://127.0.0.1:4096", "Https://example.invalid"])
def test_the_scheme_of_the_opencode_address_is_accepted_in_any_case(tmp_path: Path, url: str) -> None:
    home = tmp_path / "home"
    write_claude(home, tmp_path.resolve(), "c1")
    assert PANEL.available(context(tmp_path, home, tmp_path / "x.db", opencode_url=url)) is None


def test_a_wrong_value_is_told_by_its_key_and_never_repeated(tmp_path: Path) -> None:
    home, db = tmp_path / "hunter2-home", tmp_path / "hunter2-db"
    home.write_text("", encoding="utf-8")
    db.mkdir()
    for table, said in (
        ({"claude_home": str(home)}, "claude_home must be a folder, and it names a file"),
        ({"claude_home": ["hunter2"]}, "claude_home must be a non-empty string"),
        ({"opencode_db": str(db)}, "opencode_db must be a file, and it names a folder"),
        ({"opencode_db": {"hunter2": 1}}, "opencode_db must be a non-empty string"),
        ({"opencode_url": "https://ana:hunter2/x@web.example"}, "opencode_url must be a web address"),
    ):
        ctx = PortalContext(tmp_path, PortalConfig(tables={"sessions": table}))
        reason = PANEL.available(ctx)
        assert isinstance(reason, WrongSetting)
        assert said in reason
        assert "hunter2" not in reason


def test_the_summary_says_what_could_not_be_read(tmp_path: Path) -> None:
    project, home = tmp_path / "proj", tmp_path / "home"
    project.mkdir()
    write_claude(home, project.resolve(), "c1", extra="{broken\n")
    summary = PANEL.summary(context(project, home, tmp_path / "none.db"))
    assert summary.text == "0 active of 1 sessions · 1 unreadable skipped"
    assert summary.state == "unknown"  # part of it was not read


def test_a_source_that_could_not_be_read_is_named_and_is_never_no_session(tmp_path: Path) -> None:
    project, home, db = tmp_path / "proj", tmp_path / "home", tmp_path / "oc.db"
    project.mkdir()
    db.write_text("not a database")
    ctx = context(project, home, db)
    data = PANEL.list(ctx, {})
    assert data["sessions"] == []
    [unread] = data["unread"]
    assert (unread["source"], unread["title"]) == ("opencode", "OpenCode")
    assert unread["reason"] == "DatabaseError"
    summary = PANEL.summary(ctx)
    assert (summary.state, summary.text) == ("unknown", "no session read · OpenCode could not be read")
    write_claude(home, project.resolve(), "c1")
    summary = PANEL.summary(ctx)
    assert (summary.state, summary.text) == (
        "unknown", "0 active of the 1 sessions read · OpenCode could not be read",
    )  # fmt: skip


def test_no_session_in_sources_that_answered_is_said_and_does_not_count(tmp_path: Path) -> None:
    project, db = tmp_path / "proj", tmp_path / "oc.db"
    project.mkdir()
    make_db(db, [])
    ctx = context(project, tmp_path / "home", db)
    assert PANEL.list(ctx, {})["unread"] == []
    summary = PANEL.summary(ctx)
    assert (summary.text, summary.unset, summary.unread) == ("no session yet", True, False)
    assert (summary.state, summary.reason) == ("unknown", "")  # never ok, and no reason: the screen stays open


def test_no_session_beside_an_entry_that_was_skipped_is_not_known(tmp_path: Path) -> None:
    project, home = tmp_path / "proj", tmp_path / "home"
    project.mkdir()
    write_claude(home, tmp_path / "other", "c1")
    (home / "sessions").mkdir()
    (home / "sessions" / "live.json").write_text("{broken", encoding="utf-8")
    summary = PANEL.summary(context(project, home, tmp_path / "none.db"))
    assert (summary.state, summary.unset) == ("unknown", False)
    assert summary.text == "no session read · 1 unreadable skipped"


def test_no_session_beside_worktrees_nobody_could_list_is_not_known(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, home = tmp_path / "proj", tmp_path / "home"
    (project / ".git").mkdir(parents=True)
    write_claude(home, tmp_path / "other", "c1")
    _git(monkeypatch, "unable to read tree")
    summary = PANEL.summary(context(project, home, tmp_path / "none.db"))
    assert (summary.state, summary.unset) == ("unknown", False)
    assert summary.text == "no session read · Git worktrees could not be read"


def _git(monkeypatch: pytest.MonkeyPatch, outcome: object) -> None:
    """Answer the call that lists the worktrees with ``outcome``: an exit code, or the error it raises."""

    def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:  # noqa: ANN401
        if isinstance(outcome, Exception):
            raise outcome
        return subprocess.CompletedProcess(argv, 128, "", f"fatal: {outcome}\nmore detail\n")

    monkeypatch.setattr(subprocess, "run", run)


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        ("unable to read tree", "git failed with exit code 128"),
        (FileNotFoundError(2, "No such file or directory", "git"), "git could not run (FileNotFoundError)"),
        (subprocess.TimeoutExpired(["git"], 10), "git did not answer in 10 s"),
    ],
)
def test_worktrees_that_git_could_not_list_are_named_and_the_sessions_stay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: object, reason: str
) -> None:
    project, home = tmp_path / "proj", tmp_path / "home"
    (project / ".git").mkdir(parents=True)
    write_claude(home, project.resolve(), "c1")
    ctx = context(project, home, tmp_path / "none.db")
    _git(monkeypatch, outcome)
    data = PANEL.list(ctx, {})
    assert [s["id"] for s in data["sessions"]] == ["c1"]
    assert data["unread"] == [{"source": "worktrees", "title": "Git worktrees", "reason": reason}]
    assert data["roots"] == [str(project.resolve())]
    summary = PANEL.summary(ctx)
    assert (summary.state, summary.text) == (
        "unknown", "0 active of the 1 sessions read · Git worktrees could not be read",
    )  # fmt: skip


def test_a_project_outside_git_has_no_worktree_to_miss(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project, home = tmp_path / "proj", tmp_path / "home"
    project.mkdir()
    write_claude(home, project.resolve(), "c1")
    ctx = context(project, home, tmp_path / "none.db")
    _git(monkeypatch, "not a git repository")
    assert PANEL.list(ctx, {})["unread"] == []
    assert PANEL.summary(ctx).state == "ok"


def test_the_reply_and_the_summary_count_what_is_left_out_and_quote_no_neighbour(tmp_path: Path) -> None:
    project, home = tmp_path.resolve() / "proj", tmp_path / "home"
    (project / "sub").mkdir(parents=True)
    transcript(home, project / "sub", "silent", None)
    transcript(home, project.parent / "proj-secret", "theirs")
    ctx = context(project, home, tmp_path / "none.db")
    data = PANEL.list(ctx, {})
    assert (data["sessions"], data["unplaced"], data["skipped"]) == ([], 1, 0)
    summary = PANEL.summary(ctx)
    assert summary.text == "no session read · 1 transcript with no working folder left out"
    assert summary.state == "unknown"
    assert not summary.unset  # one left out may be a session of this project
    assert "secret" not in json.dumps(data) + summary.text
    transcript(home, project / "sub", "placed")
    transcript(home, project / "sub", "silent-too", None)
    assert PANEL.summary(ctx).text == "0 active of 1 sessions · 2 transcripts with no working folder left out"


def test_transcripts_of_another_folder_are_said_and_make_no_count_a_floor(tmp_path: Path) -> None:
    project, home = tmp_path.resolve() / "proj", tmp_path / "home"
    project.mkdir()
    before = str(project.parent / "private-before")
    transcript(home, project, "moved", before)
    ctx = context(project, home, tmp_path / "none.db")
    data = PANEL.list(ctx, {})
    assert (data["sessions"], data["elsewhere"], data["unplaced"], data["skipped"], data["unread"]) == ([], 1, 0, 0, [])
    summary = PANEL.summary(ctx)
    assert (summary.state, summary.unset) == ("unknown", True)
    assert summary.text == "no session yet · 1 transcript of another folder left out"
    assert "private-before" not in json.dumps(data) + summary.text
    transcript(home, project, "here")
    transcript(home, project, "moved-too", before)
    summary = PANEL.summary(ctx)
    assert summary.state == "ok"
    assert summary.text == "0 active of 1 sessions · 2 transcripts of another folder left out"


def test_a_cut_line_of_a_transcript_elsewhere_makes_the_panel_partial(tmp_path: Path) -> None:
    project, home = tmp_path.resolve() / "proj", tmp_path / "home"
    project.mkdir()
    path = transcript(home, project, "moved", str(project.parent / "before"))
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"type": "assist')
    ctx = context(project, home, tmp_path / "none.db")
    data = PANEL.list(ctx, {})
    assert (data["sessions"], data["skipped"], data["elsewhere"]) == ([], 1, 0)
    summary = PANEL.summary(ctx)
    assert (summary.state, summary.unset) == ("unknown", False)
    assert summary.text == "no session read · 1 unreadable skipped"

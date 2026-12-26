"""The session adapters over synthetic Claude Code transcripts and a synthetic OpenCode database."""

from __future__ import annotations

import json
import os
import shlex
import sqlite3
import time
from collections.abc import Iterator, Sequence  # noqa: TC003 - annotation of a fake
from pathlib import Path

import pytest

from bricksmith.portal.agent_sessions import scan
from bricksmith.portal.agent_sessions.claude import Claude, encode
from bricksmith.portal.agent_sessions.model import Scan, spec_of
from bricksmith.portal.agent_sessions.opencode import OpenCode, branch_of, web_address


def write_claude(home: Path, root: Path, sid: str, *, extra: str = "") -> None:
    folder = home / "projects" / encode(root)
    folder.mkdir(parents=True, exist_ok=True)
    lines = [
        {"type": "user", "cwd": str(root), "gitBranch": "plan/240-x", "timestamp": "2026-12-05T10:00:00Z"},
        {"type": "assistant", "timestamp": "2026-12-05T10:05:00Z", "message": {"id": "m1", "usage": {
            "input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100}}},
        {"type": "assistant", "message": {"id": "m1", "usage": {"input_tokens": 10, "output_tokens": 5}}},
        {"type": "assistant", "isSidechain": True, "agentId": "a1",
         "message": {"id": "m2", "usage": {"input_tokens": 1}}},
        {"type": "ai-title", "aiTitle": "First title"},
        {"type": "ai-title", "aiTitle": "Last title", "unknown": {"drift": True}},
        {"type": "cost-state", "totalCostUSD": 0.5},
    ]  # fmt: skip
    (folder / f"{sid}.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n" + extra, encoding="utf-8")


def write_replies(home: Path, root: Path, sid: str, *records: dict | str) -> None:
    folder = home / "projects" / encode(root)
    folder.mkdir(parents=True, exist_ok=True)
    lines = [r if isinstance(r, str) else json.dumps(r) for r in ({"type": "user", "cwd": str(root)}, *records)]
    (folder / f"{sid}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def reply(key: str, **usage: object) -> dict:
    return {"type": "assistant", "message": {"id": key, "usage": usage}}


FIRST_REPLY = reply("m1", input_tokens=2, output_tokens=8, cache_creation_input_tokens=40, cache_read_input_tokens=50)
BOUNDARY = {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"preTokens": 100}}


@pytest.mark.parametrize(
    ("records", "expected"),
    [
        pytest.param([FIRST_REPLY, reply("m2", input_tokens=1, output_tokens=9, cache_read_input_tokens=200)],
                     (210, ""), id="the last reply, not the sum"),
        pytest.param([], (None, "no reply with token counts yet"), id="no usage"),
        pytest.param([FIRST_REPLY, reply("err", input_tokens=0, output_tokens=0)], (100, ""), id="written by itself"),
        pytest.param([FIRST_REPLY, {**reply("a", input_tokens=7), "isSidechain": True}], (100, ""), id="subagent"),
        pytest.param([FIRST_REPLY, BOUNDARY], (None, "compacted since the last reply"), id="compacted"),
        pytest.param([FIRST_REPLY, {"type": "user", "isCompactSummary": True}],
                     (None, "compacted since the last reply"), id="compact summary"),
        pytest.param([BOUNDARY, FIRST_REPLY], (100, ""), id="a reply after compaction"),
        pytest.param([FIRST_REPLY, "{cut"], (None, "a later line could not be read"), id="unreadable after"),
        pytest.param(["{cut", FIRST_REPLY], (100, ""), id="unreadable before"),
        pytest.param(
            [reply("m1", input_tokens=0, output_tokens=0, iterations=[
                {"type": "message", "input_tokens": 3, "output_tokens": 4, "cache_read_input_tokens": 500}])],
            (507, ""), id="counts only in the iteration",
        ),
    ],
)  # fmt: skip
def test_claude_context_is_that_of_the_last_reply(
    tmp_path: Path, records: list, expected: tuple[int | None, str]
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    write_replies(tmp_path / "home", root, "s1", *records)
    (session,) = Claude(tmp_path / "home").read([root]).sessions
    assert (session.context, session.context_gap) == expected


def make_db(path: Path, rows: list[tuple]) -> None:
    connection = sqlite3.connect(path)
    connection.execute(
        "create table session (id text, parent_id text, directory text, title text, cost real, tokens_input int,"
        " tokens_output int, tokens_reasoning int, tokens_cache_read int, tokens_cache_write int,"
        " time_updated int, time_archived int)"
    )
    connection.executemany("insert into session values (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    connection.commit()
    connection.close()


def test_spec_of_reads_plan_and_spec_branches() -> None:
    assert spec_of("plan/240-agent-sessions") == "240"
    assert spec_of("spec/7") == "7"
    assert spec_of("main") == ""


def test_claude_reads_a_transcript(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    write_claude(tmp_path / "home", root, "abc12345-0000")
    result = Claude(tmp_path / "home").read([root])
    (session,) = result.sessions
    assert (session.harness, session.title, session.branch, session.spec) == (
        "claude",
        "Last title",
        "plan/240-x",
        "240",
    )
    assert session.tokens == 10 + 5 + 100 + 1  # the repeated message id counts once
    assert session.context == 15  # the latest line of the main thread; the subagent's has its own context
    assert session.cost == 0.5
    assert session.subagents == 1
    assert session.state == "ended"
    assert "claude --resume abc12345-0000" in session.resume
    assert result.skipped == 0


def test_claude_skips_malformed_lines_and_counts_them(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    write_claude(tmp_path / "home", root, "s1", extra="{not json\n[1, 2]\n")
    result = Claude(tmp_path / "home").read([root])
    assert len(result.sessions) == 1
    assert result.skipped == 1


def test_claude_live_state_from_the_sessions_directory(tmp_path: Path) -> None:
    root, home = tmp_path / "proj", tmp_path / "home"
    root.mkdir()
    write_claude(home, root, "live-1")
    write_claude(home, root, "dead-1")
    (home / "sessions").mkdir()
    (home / "sessions" / "a.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "live-1", "status": "busy"}))
    (home / "sessions" / "b.json").write_text(json.dumps({"pid": 2**30, "sessionId": "dead-1", "status": "busy"}))
    (home / "sessions" / "c.json").write_text("garbage")
    result = Claude(home).read([root])
    assert {s.id: s.state for s in result.sessions} == {"live-1": "active", "dead-1": "ended"}
    assert result.skipped == 1  # the session the damaged file names would read as ended


def test_claude_ignores_a_transcript_of_another_directory(tmp_path: Path) -> None:
    root, other = tmp_path / "proj", tmp_path / "elsewhere"
    root.mkdir()
    write_claude(tmp_path / "home", root, "s1")
    folder = tmp_path / "home" / "projects" / encode(root)
    (folder / "s2.jsonl").write_text(json.dumps({"type": "user", "cwd": str(other)}) + "\n")
    assert [s.id for s in Claude(tmp_path / "home").read([root]).sessions] == ["s1"]


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        ("http://127.0.0.1:4096/", "http://127.0.0.1:4096"),
        ("HTTPS://ana:hunter2@Web.example:8443/code/?token=hunter2#hunter2", "https://web.example:8443/code"),
        ("https://hunter2@web.example", "https://web.example"),
        ("https://ana:p@hunter2@web.example/x", "https://web.example/x"),
        ("http://ana:hunter2@[::1]:4096/x", "http://[::1]:4096/x"),
    ],
)
def test_the_web_link_keeps_only_the_place(tmp_path: Path, url: str, shown: str) -> None:
    assert web_address(url) == shown
    db = tmp_path / "oc.db"
    make_db(db, [("s1", None, str(tmp_path), "T", 0, 0, 0, 0, 0, 0, 1, None)])
    [session] = OpenCode(db, url=url).read([tmp_path]).sessions
    assert session.url.startswith(f"{shown}/")
    assert session.url.endswith("/session/s1")
    assert "hunter2" not in repr(session)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://ana:hunter2@web.example", "hunter2", "http://", "https://ana:hunter2/x@web.example", "https://ana/hunter2@web.example",
        "https://ana:1#hunter2@web.example", "https://ana:1?hunter2@web.example", "https://ana:hun ter2@web.example",
        "https://web.example\\@hunter2", "https://[hunter2", "https://web.example:hunter2", "https://web.example\nhunter2",
    ],
)  # fmt: skip
def test_an_address_that_does_not_parse_cleanly_is_refused_without_its_text(url: str) -> None:
    with pytest.raises(ValueError, match="not a web address") as caught:
        web_address(url)
    assert "hunter2" not in str(caught.value)
    assert caught.value.__suppress_context__ or caught.value.__context__ is None


def test_opencode_reads_sessions_of_the_roots(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "HEAD").write_text("ref: refs/heads/plan/12-thing\n")
    now = int(time.time() * 1000)
    db = tmp_path / "oc.db"
    make_db(db, [
        ("s-new", None, str(root), "Fresh", 0.25, 1, 2, 3, 4, 5, now, None),
        ("s-old", None, str(root / "sub"), "Old", 0, 0, 0, 0, 0, 0, now - 7_200_000, None),
        ("s-done", None, str(root), "Done", 0, 0, 0, 0, 0, 0, now, now),
        ("s-child", "s-new", str(root), "Child", 0, 0, 0, 0, 0, 0, now, None),
        ("s-else", None, str(tmp_path / "other"), "Elsewhere", 0, 0, 0, 0, 0, 0, now, None),
    ])  # fmt: skip
    result = OpenCode(db, url="http://127.0.0.1:4096/", active_seconds=1800).read([root])
    by_id = {s.id: s for s in result.sessions}
    assert sorted(by_id) == ["s-done", "s-new", "s-old"]
    assert by_id["s-new"].state == "active"
    assert by_id["s-new"].subagents == 1
    assert by_id["s-new"].tokens == 15
    assert by_id["s-new"].cost == 0.25
    assert by_id["s-new"].spec == "12"
    assert by_id["s-new"].url.startswith("http://127.0.0.1:4096/")
    assert by_id["s-new"].url.endswith("/session/s-new")
    assert by_id["s-old"].state == "idle"
    assert by_id["s-done"].state == "ended"
    assert by_id["s-new"].resume.endswith("opencode --session s-new")
    assert {(s.context, s.context_gap) for s in result.sessions} == {(None, "")}  # totals only: nothing to say


def test_opencode_missing_or_unreadable_database_never_raises(tmp_path: Path) -> None:
    assert not OpenCode(tmp_path / "none.db").exists()
    bad = tmp_path / "bad.db"
    bad.write_text("not a database")
    result = OpenCode(bad).read([tmp_path])
    assert result.sessions == []
    assert result.skipped == 0
    [unread] = result.unread  # a source that did not answer is named, not counted as one odd row
    assert unread.source == "opencode"
    assert unread.reason == "DatabaseError"


def test_claude_names_a_directory_it_cannot_list_and_keeps_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, closed, home = tmp_path / "proj", tmp_path / "closed", tmp_path / "home"
    for each, sid in ((root, "s1"), (closed, "s2")):
        each.mkdir()
        write_claude(home, each, sid)
    listed = Path.iterdir

    def guarded(self: Path) -> Iterator[Path]:
        if self.name == encode(closed):
            raise PermissionError(13, "Permission denied", str(self))
        return listed(self)

    monkeypatch.setattr(Path, "iterdir", guarded)
    result = Claude(home).read([root, closed])
    assert [s.id for s in result.sessions] == ["s1"]
    assert [u.source for u in result.unread] == ["claude"]
    assert result.partial


def test_branch_of_follows_a_worktree_git_file(tmp_path: Path) -> None:
    gitdir = tmp_path / "main" / ".git" / "worktrees" / "w"
    gitdir.mkdir(parents=True)
    (gitdir / "HEAD").write_text("ref: refs/heads/spec/9-w\n")
    work = tmp_path / "w"
    work.mkdir()
    (work / ".git").write_text(f"gitdir: {gitdir}\n")
    assert branch_of(str(work)) == "spec/9-w"
    assert branch_of(str(tmp_path / "missing")) == ""


class Boom:
    name = "boom"

    def exists(self) -> bool:
        return True

    def read(self, roots: Sequence[Path]) -> Scan:  # noqa: ARG002 - the protocol signature
        raise RuntimeError


def test_scan_merges_sources_newest_first_and_isolates_failures(tmp_path: Path) -> None:
    root, home = tmp_path / "proj", tmp_path / "home"
    root.mkdir()
    write_claude(home, root, "c1")
    db = tmp_path / "oc.db"
    make_db(db, [("o1", None, str(root), "T", 0, 0, 0, 0, 0, 0, int(time.time() * 1000), None)])
    result = scan([Boom(), Claude(home), OpenCode(db)], [root])
    assert [s.id for s in result.sessions] == ["o1", "c1"]
    assert result.skipped == 0
    assert [(u.source, u.reason) for u in result.unread] == [("boom", "RuntimeError")]


def test_claude_resume_quotes_a_directory_with_spaces_and_shell_syntax(tmp_path: Path) -> None:
    root = tmp_path / "My Proj;$(touch x)"
    root.mkdir()
    write_claude(tmp_path / "home", root, "abc12345-0000")
    (session,) = Claude(tmp_path / "home").read([root]).sessions
    assert shlex.split(session.resume) == ["cd", str(root), "&&", "claude", "--resume", "abc12345-0000"]


def test_opencode_resume_quotes_a_directory_with_spaces_and_shell_syntax(tmp_path: Path) -> None:
    root = tmp_path / "My Proj;$(touch x)"
    root.mkdir()
    db = tmp_path / "oc.db"
    make_db(db, [("s 1", None, str(root), "T", 0, 0, 0, 0, 0, 0, int(time.time() * 1000), None)])
    (session,) = OpenCode(db).read([root]).sessions
    assert shlex.split(session.resume) == ["cd", str(root), "&&", "opencode", "--session", "s 1"]


def transcript(home: Path, start: Path | str, sid: str, *cwds: str | None, head: Sequence[str] = ()) -> Path:
    """Write a transcript as Claude Code does, in the folder of the directory it was started in.

    The first lines name no folder (queue operations, the snapshot of the files); every turn then names the folder it
    ran in, which a ``cd`` changes.
    """
    folder = home / "projects" / encode(Path(start))
    folder.mkdir(parents=True, exist_ok=True)
    lines = [
        *head,
        json.dumps({"type": "queue-operation", "operation": "enqueue", "sessionId": sid}),
        json.dumps({"type": "file-history-snapshot", "messageId": "m0", "snapshot": {"trackedFileBackups": {}}}),
    ]
    lines += [
        json.dumps({"parentUuid": None, "isSidechain": False, "type": "user", "cwd": cwd, "sessionId": sid,
                    "gitBranch": "main", "timestamp": f"2026-12-05T10:0{n}:00Z"})
        for n, cwd in enumerate(cwds or (str(start),))
        if cwd is not None
    ]  # fmt: skip
    path = folder / f"{sid}.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def places(tmp_path: Path) -> tuple[Path, Path]:
    """A store and a project root, resolved as ``roots()`` gives it."""
    base = tmp_path.resolve()
    (base / "a" / "proj" / "sub").mkdir(parents=True)
    return base / "home", base / "a" / "proj"


def listed(result: Scan) -> dict[str, str]:
    assert len({s.id for s in result.sessions}) == len(result.sessions)
    return {s.id: s.directory for s in result.sessions}


def test_claude_lists_a_session_started_in_a_subfolder(places: tuple[Path, Path]) -> None:
    home, root = places
    transcript(home, root / "sub", "below")
    transcript(home, root / "sub" / "deep" / "er", "deeper")
    result = Claude(home).read([root])
    assert listed(result) == {"below": str(root / "sub"), "deeper": str(root / "sub" / "deep" / "er")}
    assert (result.skipped, result.unplaced, result.partial) == (0, 0, False)
    (below,) = [s for s in result.sessions if s.id == "below"]
    assert shlex.split(below.resume) == ["cd", str(root / "sub"), "&&", "claude", "--resume", "below"]


@pytest.mark.parametrize("neighbour", ["proj-x", "proj.x", "proj sub", "proj_old", "proj2", "pro"])
def test_claude_leaves_a_neighbour_project_alone(places: tuple[Path, Path], neighbour: str) -> None:
    home, root = places
    other = root.parent / neighbour
    transcript(home, other, "theirs", head=["{cut"])
    transcript(home, other / "sub", "theirs-below")
    result = Claude(home).read([root])
    assert (result.sessions, result.skipped, result.unplaced, result.unread) == ([], 0, 0, [])


def test_claude_places_a_session_by_the_folder_it_started_and_is_in(places: tuple[Path, Path]) -> None:
    home, root = places
    other = str(root.parent / "proj-x")
    transcript(home, other, "came-in", other, str(root / "sub"))
    transcript(home, root / "sub", "went-out", str(root / "sub"), other)
    transcript(home, root / "sub", "moved", str(root / "sub"), str(root))
    assert listed(Claude(home).read([root])) == {"moved": str(root)}


def test_claude_resolves_dots_links_and_slashes_of_a_written_folder(places: tuple[Path, Path]) -> None:
    home, root = places
    outside = root.parent / "outside"
    outside.mkdir()
    (root / "link-out").symlink_to(outside)
    (root.parent / "link-in").symlink_to(root / "sub")
    store = root / "sub"  # the folder the transcripts are filed under
    transcript(home, store, "dots-out", f"{root}/sub/../../outside")
    transcript(home, store, "link-out", f"{root}/link-out")
    transcript(home, store, "relative", "sub")
    transcript(home, store, "dots-in", f"{root}/other/../sub")
    transcript(home, store, "link-in", str(root.parent / "link-in"))
    transcript(home, store, "slash", f"{root}/sub/")
    result = Claude(home).read([root])
    assert listed(result) == dict.fromkeys(("dots-in", "link-in", "slash"), str(root / "sub"))
    assert result.unplaced == 1  # the relative one names no folder


def test_claude_lists_each_session_once_over_nested_roots(places: tuple[Path, Path]) -> None:
    home, root = places
    worktree = root / ".worktrees" / "slot-1"
    transcript(home, root, "main")
    transcript(home, worktree, "slot")
    transcript(home, worktree / "src", "slot-below")
    transcript(home, root / "sub", "below")
    result = Claude(home).read([root, worktree, root / "sub"])
    assert listed(result) == {
        "main": str(root), "slot": str(worktree), "slot-below": str(worktree / "src"), "below": str(root / "sub")
    }  # fmt: skip


def test_claude_lists_a_session_filed_twice_once_with_its_latest_copy(places: tuple[Path, Path]) -> None:
    home, root = places
    transcript(home, root, "same")
    transcript(home, root / "sub", "same", str(root / "sub"), str(root / "sub"))
    assert listed(Claude(home).read([root])) == {"same": str(root / "sub")}


def test_claude_counts_a_transcript_below_that_names_no_folder(
    places: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    home, root = places
    transcript(home, root / "sub", "silent", None)
    transcript(home, root / "sub", "empty").write_text("")
    transcript(home, root / "sub", "half", None, head=["{cut"])
    transcript(home, root / "sub", "closed")
    transcript(home, root / "sub", "late", head=["{cut"])
    opened = Path.open

    def guarded(self: Path, *args: object, **kwargs: object) -> object:
        if self.name == "closed.jsonl":
            raise PermissionError(13, "Permission denied", str(self))
        return opened(self, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(Path, "open", guarded)
    result = Claude(home).read([root])
    assert listed(result) == {"late": str(root / "sub")}  # no fallback to the root for the others
    assert result.unplaced == 2  # silent, empty
    assert result.skipped == 3  # closed, half, and the broken line of the one listed
    assert result.partial


def test_claude_reads_every_folder_below(places: tuple[Path, Path]) -> None:
    home, root = places
    for n in range(120):
        transcript(home, root / f"part-{n}", f"s{n}")
    assert len(Claude(home).read([root]).sessions) == 120


def test_claude_names_no_path_of_a_folder_below_it_cannot_list(
    places: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    home, root = places
    transcript(home, root, "own")
    theirs = transcript(home, root.parent / "proj-secret", "theirs").parent
    listed_dir = Path.iterdir

    def guarded(self: Path) -> Iterator[Path]:
        if self == theirs:
            raise PermissionError(13, "Permission denied", str(self))
        return listed_dir(self)

    monkeypatch.setattr(Path, "iterdir", guarded)
    result = Claude(home).read([root])
    assert [s.id for s in result.sessions] == ["own"]
    assert [(u.source, u.reason) for u in result.unread] == [("claude", "permission denied; ask the owner for access")]

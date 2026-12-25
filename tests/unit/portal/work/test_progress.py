"""Age, task counts, blocked and commits, over a store written by the project's real ``cq`` launcher."""

from __future__ import annotations

import os
import subprocess
import sys
from typing import TYPE_CHECKING, Any, cast

import pytest

from bricksmith.portal.panel import Partial, PortalContext
from bricksmith.portal.panels.portfolio import Portfolio
from bricksmith.portal.panels.tasks import Tasks, _commit_page
from bricksmith.portal.work import GitStoreSource
from bricksmith.portal.work.source import WorkError
from tests.fixtures.portal_clock import BEHIND, clock_at

from . import test_deliveries
from .test_deliveries import _close, _source, store  # noqa: F401 - the fixture over the real launcher

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

SHA = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture(autouse=True)
def _evening_behind_utc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Run every test in an evening whose UTC day is already tomorrow, whatever the hour of the run."""
    with clock_at(tmp_path, *BEHIND) as launcher:
        monkeypatch.setattr(test_deliveries, "CQ", launcher)
        yield


def _tasks(run: Callable[..., None], spec: str, *lines: str) -> None:
    run("section", spec, "Tasks", "--write", stdin="## Tasks\n\n" + "".join(f"{line}\n" for line in lines))


def _seed(run: Callable[..., None]) -> None:
    for n, title in enumerate(("Label the trays", "Water the beds", "Graft the pears"), 1):
        run("new", f"s{n}", "--title", title)
    _tasks(run, "2", "- [x] 1.1 Fill the can", f"      commit: {SHA}", "- [!] 1.2 Find the hose", "- [ ] 1.3 Water")
    _tasks(run, "3", "- [x] 1.1 Cut the scion", "- [ ] 1.2 Bind it")
    run("push")


def test_both_sources_count_the_boxes_and_date_the_open_specs(store: tuple[Path, Callable[..., None]]) -> None:  # noqa: F811
    repo, run = store
    _seed(run)
    for work in (_source(repo), GitStoreSource(repo)):
        rows = {s.id: s for s in work.specs() if s.phase == "plans"}
        found = {i: (s.checked, s.total, s.blocked, s.tasks_unread) for i, s in rows.items()}
        assert found == {"1": (0, 0, 0, ""), "2": (1, 3, 1, ""), "3": (1, 2, 0, "")}, type(work).__name__
        assert [s.age_days for s in rows.values()] == [0, 0, 0], type(work).__name__
        assert [(w.spec, w.kind) for w in work.waiting()] == [("2", "decision")], type(work).__name__
        detail = work.spec("2")
        assert [t.commit for t in detail.tasks] == [SHA, "", ""], type(work).__name__
        assert detail.commits_unread == ""
        assert [t.commit for t in work.spec("3").tasks] == ["", ""]
        assert work.spec("1").tasks == ()


def test_a_launcher_that_cannot_count_says_so_and_never_zero(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
) -> None:
    repo, run = store
    _seed(run)
    work = _source(repo)
    real = work._run  # noqa: SLF001

    def older(args: list[str], stdin: str | None = None) -> tuple[int, object]:
        return (2, None) if "--specs" in args else real(args, stdin)

    work._run = older  # type: ignore[method-assign]  # noqa: SLF001 - an older launcher refuses the flag
    rows = work.specs()
    assert [(s.checked, s.blocked) for s in rows] == [(None, None)] * 3
    assert all(s.tasks_unread for s in rows)
    assert work.tasks_of(["2"]) == {"2": None}


def test_more_specs_than_one_call_takes_are_counted_in_twenties(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
) -> None:
    repo, run = store
    for n in range(1, 22):
        run("new", f"s{n}", "--title", f"Bed {n}")
    run("push")
    work = _source(repo)
    real, asked = work._run, []  # noqa: SLF001

    def spy(args: list[str], stdin: str | None = None) -> tuple[int, object]:
        if "--specs" in args:
            asked.append(len(args[args.index("--specs") + 1].split(",")))
        return real(args, stdin)

    work._run = spy  # type: ignore[method-assign]  # noqa: SLF001
    assert [s.total for s in work.specs()] == [0] * 21
    assert sorted(asked) == [1, 20]


def test_an_epic_gives_each_member_its_boxes_and_a_blocked_box_blocks_it(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
) -> None:
    repo, run = store
    run("new", "grove", "--title", "Plant the grove", "--level", "epic")
    for n, title in enumerate(("Graft the pears", "Mulch the paths", "Water the beds"), 2):
        run("new", f"m{n}", "--title", title)
        run("link", "add", "1", str(n))
    _tasks(run, "2", "- [x] 1.1 Cut", "- [!] 1.2 Bind")
    _close(run, "3")
    _close(run, "4", "abandoned")
    run("push")
    for work in (_source(repo), GitStoreSource(repo)):
        members = {m.spec: m for m in work.epic("1").members}
        first = members["2"]
        assert (first.status, first.checked, first.total, first.age_days) == ("blocked", 1, 2, 0), type(work).__name__
        assert (members["3"].status, members["3"].age_days) == ("done", None), type(work).__name__
        assert members["4"].status == "dropped", type(work).__name__
        assert work.tasks_of(["3", "4"]) == {
            "3": {"checked": 0, "blocked": 0, "total": 0},
            "4": {"checked": 0, "blocked": 0, "total": 0},
        }, type(work).__name__


def _older(work: Any) -> None:  # noqa: ANN401 - the launcher source
    """Make the launcher refuse ``status --specs``, as one from before it does."""
    real = work._run  # noqa: SLF001

    def run(args: list[str], stdin: str | None = None) -> tuple[int, object]:
        return (2, None) if "--specs" in args else real(args, stdin)

    work._run = run  # noqa: SLF001


def test_no_reason_repeats_what_the_launcher_quoted(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
) -> None:
    repo, run = store
    run("new", "grove", "--title", "Plant the grove", "--level", "epic")
    run("new", "m2", "--title", "Graft the pears")
    run("link", "add", "1", "2")
    run("push")
    work = _source(repo)
    real = work._run  # noqa: SLF001
    quoted = "fatal: unable to access 'https://ana:pippin-secret@git.example.invalid/orchard.git'"

    def refusing(args: list[str], stdin: str | None = None) -> tuple[int, object]:
        if "--specs" in args:
            return 2, {"ok": False, "code": "sp-store-unreadable", "message": quoted}
        return real(args, stdin)

    work._run = refusing  # type: ignore[method-assign]  # noqa: SLF001
    ctx = PortalContext(repo, None)  # type: ignore[arg-type]
    tasks, portfolio = Tasks(cast("Any", work)), Portfolio(cast("Any", work))
    said = [
        tasks.board(ctx, {}), tasks.decide(ctx, {}), tasks.epic(ctx, {"id": "1"}), tasks.spec(ctx, {"id": "2"}),
        tasks.summary(ctx), tasks.inbox(ctx), portfolio.portfolio(ctx, {}), portfolio.gantt(ctx, {}),
        portfolio.summary(ctx), work.specs(), work.epic("1"),
    ]  # fmt: skip
    assert "pippin-secret" not in repr(said)
    assert "sp-store-unreadable" in said[0]["tasks_unread"]["reason"]


def _cards(board: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["id"]: c for column in board["columns"] for c in column["cards"]}


def test_the_board_the_queue_and_the_spec_say_a_blocked_task_on_both_sources(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
) -> None:
    repo, run = store
    _seed(run)
    ctx = PortalContext(repo, None)  # type: ignore[arg-type]
    for work in (_source(repo), GitStoreSource(repo)):
        panel = Tasks(cast("Any", work))
        board = panel.board(ctx, {})
        cards = _cards(board)
        assert not isinstance(board, Partial)
        assert (cards["2"]["blocked"], cards["2"]["progress"]) == (True, {"done": 1, "total": 3}), type(work).__name__
        assert (cards["3"]["started"], cards["3"]["progress"]) == (True, {"done": 1, "total": 2})
        assert (cards["1"]["started"], cards["1"]["progress"], cards["1"]["age_days"]) == (False, None, 0)
        assert cards["2"]["waits"]["kind"] == "decision"
        assert [i["spec"] for i in panel.decide(ctx, {})["items"]] == ["2"]
        assert [i.id for i in panel.inbox(ctx)] == ["decision-2"]
        assert panel.summary(ctx).waiting == 1
        spec = panel.spec(ctx, {"id": "2"})
        assert (spec["blocked"], spec["waits"]["kind"]) == (True, "decision")
        assert [t.get("commit") for t in spec["tasks"]] == [SHA, None, None]


def test_counts_that_were_not_read_are_never_none_waiting(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
) -> None:
    repo, run = store
    _seed(run)
    work = _source(repo)
    _older(work)
    panel, ctx = Tasks(cast("Any", work)), PortalContext(repo, None)  # type: ignore[arg-type]
    board, decide, summary = panel.board(ctx, {}), panel.decide(ctx, {}), panel.summary(ctx)
    assert isinstance(board, Partial)
    assert isinstance(decide, Partial)
    assert board["tasks_unread"]["count"] == 3
    assert decide["tasks_unread"]["count"] == 3
    assert (summary.state, summary.waiting, summary.partial, summary.unread) == ("unknown", 1, True, False)
    assert "decisions not all known" in summary.text
    assert [i.kind for i in panel.inbox(ctx)] == ["unread"]
    card = _cards(board)["2"]
    assert (card["progress"], card["blocked_tasks"]) == (None, None)
    assert card["tasks_unread"]


def test_an_epic_and_the_portfolio_do_not_say_on_track_over_boxes_not_read(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
) -> None:
    repo, run = store
    run("new", "grove", "--title", "Plant the grove", "--level", "epic")
    run("new", "m2", "--title", "Graft the pears")
    run("link", "add", "1", "2")
    run("push")
    work = _source(repo)
    _older(work)
    ctx = PortalContext(repo, None)  # type: ignore[arg-type]
    epic = Tasks(cast("Any", work)).epic(ctx, {"id": "1"})
    assert isinstance(epic, Partial)
    assert (epic["health"]["key"], epic["progress"]["unchecked"]) == ("unread", 1)
    found = Portfolio(cast("Any", work)).portfolio(ctx, {})
    assert isinstance(found, Partial)
    assert found["figures"]["unchecked"] == 1
    assert found["rows"][0]["health"]["key"] == "unread"
    assert (found["rows"][0]["next"], found["rows"][0]["next_unread"]) == (None, True)
    assert Portfolio(cast("Any", work)).summary(ctx).state == "unknown"


def test_the_epic_screen_gives_open_and_closed_members_their_boxes(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
) -> None:
    repo, run = store
    run("new", "grove", "--title", "Plant the grove", "--level", "epic")
    for n, title in enumerate(("Graft the pears", "Mulch the paths"), 2):
        run("new", f"m{n}", "--title", title)
        run("link", "add", "1", str(n))
    _tasks(run, "2", "- [!] 1.1 Bind")
    _tasks(run, "3", "- [x] 1.1 Spread")
    _close(run, "3")
    run("push")
    for work in (_source(repo), GitStoreSource(repo)):
        epic = Tasks(cast("Any", work)).epic(PortalContext(repo, None), {"id": "1"})  # type: ignore[arg-type]
        found = {m["spec"]: (m["kind"], m["checked"], m["total"], m["age_days"]) for m in epic["members"]}
        assert found == {"2": ("blocked", 0, 1, 0), "3": ("done", 1, 1, None)}, type(work).__name__
        assert epic["progress"]["blocked"] == 1


def test_an_epic_that_lists_no_spec_keeps_the_rule_of_each_source(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
) -> None:
    repo, run = store
    run("new", "grove", "--title", "Plant the grove", "--level", "epic")
    run("push")
    launcher, branch = _source(repo), GitStoreSource(repo)
    # the launcher says the level; the store branch knows an epic by its work item type or by the specs it lists
    assert [e.id for e in launcher.epics()] == ["1"]
    assert branch.epics() == []
    ctx = PortalContext(repo, None)  # type: ignore[arg-type]
    assert list(_cards(Tasks(cast("Any", launcher)).board(ctx, {}))) == []
    assert list(_cards(Tasks(cast("Any", branch)).board(ctx, {}))) == ["1"]
    assert launcher.epic("1").members == ()
    assert Tasks(cast("Any", launcher)).epic(ctx, {"id": "1"})["members"] == []
    with pytest.raises(WorkError) as refused:
        branch.epic("1")
    assert refused.value.code == "work-not-epic"


@pytest.mark.parametrize(
    ("url", "page"),
    [
        ("git@github.com:acme/orchard.git", "https://github.com/acme/orchard/commit/"),
        ("https://user:secret@github.com/acme/orchard", "https://github.com/acme/orchard/commit/"),
        ("ssh://git@gitlab.com:22/acme/beds/orchard.git", "https://gitlab.com/acme/beds/orchard/-/commit/"),
        ("git@bitbucket.org:acme/orchard.git", "https://bitbucket.org/acme/orchard/commits/"),
        ("https://git.example.invalid/acme/orchard.git", ""),
        ("https://ana:se@cr:et@github.com/acme/orchard.git", "https://github.com/acme/orchard/commit/"),
        ("https://github.com/acme/orchard.git?private_token=secret", ""),
        ("https://ana:secret/x@github.com/acme/orchard.git", ""),
        ("ana:secret@github.com:acme/orchard.git", ""),
        ("/srv/git/orchard.git", ""),
    ],
)
def test_a_commit_links_only_where_the_host_is_known(tmp_path: Path, url: str, page: str) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "remote", "add", "origin", url], check=True)
    assert _commit_page(tmp_path) == page
    assert "secret" not in _commit_page(tmp_path)


def _gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fake only the network: ``gh`` says the pull request is still open."""
    bin_dir = tmp_path / "gh-open"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f'#!{sys.executable}\nprint(\'{{"state": "OPEN", "mergedAt": null, "number": 7}}\')\n')
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


@pytest.mark.parametrize("status", ["dropped", "unverified", "unmerged"])
def test_every_member_status_of_the_launcher_keeps_its_boxes_or_says_why_not(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
) -> None:
    repo, run = store
    run("new", "grove", "--title", "Plant the grove", "--level", "epic")
    run("new", "m2", "--title", "Graft the pears")
    run("link", "add", "1", "2")
    _tasks(run, "2", "- [x] 1.1 Cut")
    _close(run, "2", "abandoned" if status == "dropped" else "done")
    if status != "dropped":
        run("record", "2", "pr", "--set", "number=7", "--set", "url=https://example.invalid/pr/7")
    run("push")
    if status == "unmerged":
        _gh(tmp_path, monkeypatch)
    elif status == "unverified":
        bin_dir = tmp_path / "gh-gone"
        bin_dir.mkdir()
        (bin_dir / "gh").write_text(f"#!{sys.executable}\nraise SystemExit(1)\n")
        (bin_dir / "gh").chmod(0o755)
        monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    work = _source(repo)
    assert [m.status for m in work.epic("1").members] == [status]
    epic = Tasks(cast("Any", work)).epic(PortalContext(repo, None), {"id": "1"})  # type: ignore[arg-type]
    (member,) = epic["members"]
    expected = (None, None, "") if status == "unverified" else (1, 1, "")
    assert (member["checked"], member["total"], member["tasks_unread"]) == expected
    assert member["age_days"] is None
    assert "unchecked" not in epic["progress"]


def test_a_board_of_sixty_cards_gives_each_its_age_and_progress_in_calls_of_twenty(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
) -> None:
    repo, run = store
    expected: dict[str, tuple[int, dict[str, int]]] = {}
    for n in range(1, 61):
        run("new", f"s{n}", "--title", f"Bed {n}")
        done, total = n % 4 + 1, n % 4 + 1 + n % 3
        _tasks(run, str(n), *(f"- [{'x' if i < done else ' '}] 1.{i + 1} Weed" for i in range(total)))
        expected[str(n)] = (0, {"done": done, "total": total})
    run("push")
    work = _source(repo)
    real, asked = work._run, []  # noqa: SLF001

    def spy(args: list[str], stdin: str | None = None) -> tuple[int, object]:
        asked.append(args)
        return real(args, stdin)

    work._run = spy  # type: ignore[method-assign]  # noqa: SLF001
    board = Tasks(cast("Any", work)).board(PortalContext(repo, None), {})  # type: ignore[arg-type]
    assert not isinstance(board, Partial)
    assert {i: (c["age_days"], c["progress"]) for i, c in _cards(board).items()} == expected
    counted = [args[args.index("--specs") + 1].split(",") for args in asked if "--specs" in args]
    assert [len(ids) for ids in counted] == [20, 20, 20]
    assert sorted(i for ids in counted for i in ids) == sorted(expected)
    assert sorted(args[0] for args in asked) == ["list", "rank", "status", "status", "status"]  # none per card


def test_an_unmerged_member_whose_tasks_were_not_read_is_unchecked_for_the_health_too(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, run = store
    run("new", "grove", "--title", "Plant the grove", "--level", "epic")
    run("new", "m2", "--title", "Graft the pears")
    run("link", "add", "1", "2")
    _close(run, "2")
    run("record", "2", "pr", "--set", "number=7", "--set", "url=https://example.invalid/pr/7")
    run("push")
    _gh(tmp_path, monkeypatch)
    work, ctx = _source(repo), PortalContext(repo, None)  # type: ignore[arg-type]
    _older(work)
    epic = Tasks(cast("Any", work)).epic(ctx, {"id": "1"})
    assert [m["status"] for m in epic["members"]] == ["unmerged"]
    assert (epic["progress"]["unchecked"], epic["health"]["key"]) == (1, "unread")
    found = Portfolio(cast("Any", work)).portfolio(ctx, {})
    assert (found["figures"]["unchecked"], found["rows"][0]["health"]["key"]) == (1, "unread")


def test_an_epic_with_a_blocked_member_box_has_no_blocked_bar_of_its_own(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
) -> None:
    repo, run = store
    run("new", "grove", "--title", "Plant the grove", "--level", "epic")
    run("new", "m2", "--title", "Graft the pears")
    run("link", "add", "1", "2")
    _tasks(run, "1", "- [!] S1 Graft the pears \u2014 spec: #2")
    run("target", "1", "2030-01-01")
    run("push")
    # the store branch counts the member's box and the launcher does not; only the launcher reads the dates
    work = GitStoreSource(repo)
    work.schedule = _source(repo).schedule  # type: ignore[method-assign]
    rows = {s.id: s for s in work.specs()}
    assert (rows["1"].is_epic, rows["1"].blocked, rows["1"].stage != "blocked") == (True, 1, True)
    assert [w.spec for w in work.waiting()] == []
    ctx = PortalContext(repo, None)  # type: ignore[arg-type]
    bars = {b["id"]: b["state"] for b in Portfolio(cast("Any", work)).gantt(ctx, {})["bars"]}
    assert bars["1"] == "open"


def test_blocked_tasks_not_read_leave_the_summaries_saying_that_not_all_is_known(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
) -> None:
    repo, run = store
    run("new", "grove", "--title", "Plant the grove", "--level", "epic")
    run("new", "m2", "--title", "Graft the pears")
    run("link", "add", "1", "2")
    run("push")
    work = _source(repo)
    _older(work)
    ctx = PortalContext(repo, None)  # type: ignore[arg-type]
    # Tasks counts its item for what was not read; Portfolio lists none, so its floor counts nothing
    for panel, counted in ((Tasks(cast("Any", work)), 1), (Portfolio(cast("Any", work)), 0)):
        summary = panel.summary(ctx)
        assert (summary.state, summary.waiting, summary.partial) == ("unknown", counted, True), panel.id
        assert len(panel.inbox(ctx)) == counted, panel.id

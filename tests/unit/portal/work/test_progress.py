"""Age, task counts, blocked and commits, over a store written by the project's real ``cq`` launcher."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.portal.work import GitStoreSource

from .test_deliveries import _close, _source, store  # noqa: F401 - the fixture over the real launcher

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

SHA = "0123456789abcdef0123456789abcdef01234567"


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

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from bricksmith.portal.work.gitstore import GitStoreSource, parse_frontmatter, split_sections
from bricksmith.portal.work.source import WorkError

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

FULL = "\n".join(
    f"## {h}\n\nbody\n"
    for h in (
        "Problem",
        "Proposal",
        "Out of Scope",
        "Impact",
        "Validation",
        "Design",
        "Alternatives Considered",
        "Open Decisions",
        "Risks",
        "Handoff",
    )
)

EPIC = """---
title: "Epic one"
date: 2026-01-01
workItemType: epic
---

# Epic one

## Problem

p

## Tasks

### 1. First
- [x] S1 Foundation — spec: #2
- [ ] S2 Screens — spec: #3 — after: S1

### 2. Second
- [ ] S3 Polish — spec: #4 — after: S1,S2
"""


def spec(title: str, extra: str = "", body: str = "## Problem\n\nx\n") -> str:
    return f"---\ntitle: {title}\ndate: 2026-01-01\n{extra}---\n\n# {title}\n\n{body}"


@pytest.fixture
def gitstore_store(make_store: Callable[[dict[str, str]], Path]) -> GitStoreSource:
    tasks = "## Tasks\n\n- [x] 1.1 a\n- [ ] 1.2 b\n"
    repo = make_store(
        {
            "specs/1.md": EPIC,
            "specs/3.md": spec("Captured"),
            "specs/4.md": spec("Ready", body=FULL + "\n" + tasks),
            "specs/5.md": spec("Approved", "approved: {date: 2026-01-02, by: human}\n", FULL + tasks),
            "specs/archive/2.md": spec("Done", "epic: 1\noutcome: done\n"),
            "specs/.next-id": "6\n",
        }
    )
    return GitStoreSource(repo)


def test_frontmatter_subset() -> None:
    data = parse_frontmatter(
        'title: "A: b"\nn: 4\nflag: true\nbranch: {base: main, work: x}\n'
        "priority:\n  level: 2\n  complexity: low\ntags:\n  - a\n  - b\nnone:\n"
    )
    assert data == {
        "title": "A: b",
        "n": 4,
        "flag": True,
        "branch": {"base": "main", "work": "x"},
        "priority": {"level": 2, "complexity": "low"},
        "tags": ["a", "b"],
        "none": None,
    }


def test_split_sections() -> None:
    assert split_sections("intro\n## A\n\nx\n## B\ny") == {"A": "x", "B": "y"}


def test_specs_with_derived_stages(gitstore_store: GitStoreSource) -> None:
    by_id = {s.id: s for s in gitstore_store.specs()}
    assert [s.id for s in gitstore_store.specs()] == ["1", "2", "3", "4", "5"]
    assert by_id["2"].stage == "archive"
    assert by_id["2"].phase == "archive"
    assert by_id["3"].stage == "captured"
    assert by_id["4"].stage == "ready"
    assert by_id["5"].stage == "approved"
    assert all(s.stage_derived for s in by_id.values())
    assert by_id["2"].epic == "1"


def test_spec_detail(gitstore_store: GitStoreSource) -> None:
    detail = gitstore_store.spec("4")
    assert detail.ready
    assert not detail.approved
    assert [t.checked for t in detail.tasks] == [True, False]
    assert gitstore_store.spec("3").missing[0] == "Proposal"
    assert gitstore_store.spec("5").approved
    with pytest.raises(WorkError) as err:
        gitstore_store.spec("99")
    assert err.value.code == "sp-not-found"


def test_epic_membership_from_tasks(gitstore_store: GitStoreSource) -> None:
    assert [e.id for e in gitstore_store.epics()] == ["1"]
    epic = gitstore_store.epic("1")
    assert [m.label for m in epic.members] == ["S1", "S2", "S3"]
    s2, s3 = epic.members[1], epic.members[2]
    assert s2.after == ("S1",)
    assert s2.waiting_on == ()
    assert s3.after == ("S1", "S2")
    assert s3.waiting_on == ("S2",)
    assert s2.group == 1
    assert s3.group == 2
    assert epic.members[0].status == "done"
    assert epic.progress.done == 1
    assert epic.progress.total == 3
    assert epic.progress.ready == 1
    with pytest.raises(WorkError) as err:
        gitstore_store.epic("3")
    assert err.value.code == "work-not-epic"


def test_waiting_schedule_activity(gitstore_store: GitStoreSource) -> None:
    assert [w.spec for w in gitstore_store.waiting()] == ["4"]
    assert gitstore_store.schedule().nodes == ()
    events = gitstore_store.activity()
    assert events
    assert events[0].kind == "commit"


def test_writes_are_refused(gitstore_store: GitStoreSource) -> None:
    for call in (
        lambda: gitstore_store.capture("t", "p"),
        lambda: gitstore_store.approve("4"),
        lambda: gitstore_store.rank("4", before="3"),
        lambda: gitstore_store.note("4", "x"),
    ):
        with pytest.raises(WorkError) as err:
            call()
        assert err.value.code == "work-read-only"


def test_missing_store_branch(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    with pytest.raises(WorkError) as err:
        GitStoreSource(tmp_path).specs()
    assert err.value.code == "work-store-missing"


def test_detail_carries_bodies_records_complexity_assignee_and_tags(
    make_store: Callable[[dict[str, str]], Path],
) -> None:
    extra = (
        "priority: {complexity: high, level: 3}\nowner: ana\ntags: [portal, ui]\n"
        "branch: {base: main, work: plan/9-x}\npr: {number: 12, url: https://example.invalid/pull/12}\n"
    )
    body = "## Problem\n\n<!-- guidance -->\nThe **problem**.\n\n## Discoveries\n\n- found one\n"
    repo = make_store({"specs/9.md": spec("Rich", extra, body)})
    detail = GitStoreSource(repo).spec("9")
    assert detail.bodies == {"Problem": "The **problem**.", "Discoveries": "- found one"}
    assert detail.record_values["branch"] == {"base": "main", "work": "plan/9-x"}
    assert detail.record_values["pr"]["url"] == "https://example.invalid/pull/12"
    assert "title" not in detail.record_values
    assert (detail.summary.complexity, detail.summary.assignee, detail.summary.tags) == (
        "high",
        "ana",
        ("portal", "ui"),
    )


BLOCKED = "## Tasks\n\n- [x] 1.1 Sow\n- [!] 1.2 Water — blocked: the pump is broken\n"
APPROVED = "approved: {date: 2026-01-02, by: human}\n"


def test_a_blocked_task_blocks_its_spec_and_waits_for_a_decision(make_store: Callable[[dict[str, str]], Path]) -> None:
    store = GitStoreSource(
        make_store({
            "specs/1.md": EPIC.replace("- [ ] S3 Polish", "- [!] S3 Polish"),
            "specs/3.md": spec("Water the beds", APPROVED, FULL + BLOCKED),
            "specs/4.md": spec("Polish the gate"),
            "specs/archive/2.md": spec("Closed", APPROVED + "outcome: done\n", BLOCKED),
        })
    )  # fmt: skip
    stages = {s.id: s.stage for s in store.specs()}
    assert stages == {
        "1": "designed",
        "2": "archive",
        "3": "blocked",
        "4": "captured",
    }  # a member's box does not block the epic
    assert [(t.checked, t.blocked) for t in store.spec("3").tasks] == [(True, False), (False, True)]
    assert [(w.spec, w.kind) for w in store.waiting()] == [("3", "decision")]
    epic = store.epic("1")
    assert [m.status for m in epic.members] == ["done", "blocked", "blocked"]
    assert (epic.progress.blocked, epic.progress.ready) == (2, 0)


def test_a_listed_spec_the_store_does_not_hold_is_not_known(make_store: Callable[[dict[str, str]], Path]) -> None:
    store = GitStoreSource(make_store({"specs/1.md": EPIC, "specs/3.md": spec("Captured")}))
    epic = store.epic("1")
    assert [m.status for m in epic.members] == ["missing", "open", "missing"]


def test_the_store_branch_says_that_it_reads_no_dates(gitstore_store: GitStoreSource) -> None:
    assert gitstore_store.schedule().unread == "dates are not read without the launcher"


def test_a_folder_that_could_not_be_listed_is_not_an_empty_store(
    gitstore_store: GitStoreSource, monkeypatch: pytest.MonkeyPatch
) -> None:
    git = gitstore_store._git  # noqa: SLF001 - the one seam a git failure passes through

    def slow(*args: str) -> str:
        if args[0] == "ls-tree":
            raise WorkError("work-timeout", "git exceeded 30.0s")  # noqa: EM101 - a fixed message
        return git(*args)

    monkeypatch.setattr(gitstore_store, "_git", slow)
    with pytest.raises(WorkError):
        gitstore_store.specs()

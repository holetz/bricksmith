from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.portal.work.approval import text_version
from bricksmith.portal.work.cli import QuenchingCliSource
from bricksmith.portal.work.source import WorkConflictError, WorkError, WorkRefusedError, WorkUnknownError

if TYPE_CHECKING:
    from pathlib import Path

    from tests.fixtures.portal_work import FakeCq

ENVELOPE = {"schema": "management/v1", "version": "1.8.0", "ok": True}


def source(fake: FakeCq, tmp_path: Path) -> QuenchingCliSource:
    return QuenchingCliSource(tmp_path, launcher=fake.launcher, ttl=1000)


def specs_args(fake: FakeCq) -> list[list[str]]:
    out = []
    for call in fake.calls():
        argv = call["argv"]
        out.append(argv[argv.index("specs") + 1 :])
    return out


def rank_reply(fake: FakeCq, levels: dict[int, int]) -> None:
    fake.reply(
        "rank",
        {**ENVELOPE, "specs": [{"rank": r, "id": i, "stage": "ready", "group": [3], "priority": {"level": r}}
                               for i, r in levels.items()]},
    )  # fmt: skip
    fake.reply("list --full", {**ENVELOPE, "specs": []})


def test_capture_is_one_write_that_carries_the_problem(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply("new read-the-store --title=Read the store", {"ok": True, "id": 42})
    result = source(fake_cq, tmp_path).capture("Read the store", "\n    indented first line\nIt is slow.\n\n")
    assert (result.ok, result.spec_id) == (True, "42")
    assert [c["stdin"] for c in fake_cq.calls()] == ["## Problem\n\n    indented first line\nIt is slow.\n"]


SECRET = "hunter2-tide-of-larks"  # noqa: S105 - looked for in what is shown


@pytest.mark.parametrize(
    ("code", "said"),
    [
        ("sp-bad-title", "The title has a line break or a control character. Nothing was written."),
        ("sp-write-unclosed-fence", "The problem opens a code block and does not close it. Nothing was written."),
        ("sp-leak", ("The title or the problem has what looks like a secret or a private name, which the store does "
                    "not keep: take it out. Nothing was written.")),
        ("sp-something-new", ""),
        ("sp-role-forbidden", f"the launcher quotes {SECRET}"),
    ],
)  # fmt: skip
def test_a_refused_capture_names_the_field_and_not_its_text(
    fake_cq: FakeCq, tmp_path: Path, code: str, said: str
) -> None:
    fake_cq.reply("new", {"ok": False, "code": code, "message": f"the launcher quotes {SECRET}"}, code=2)
    fake_cq.reply("new check --title=x --check", {"ok": False, "code": "fake-other"}, code=2)
    fake_cq.reply("new check --title=Seeds --check", {"ok": False, "code": "fake-other"}, code=2)
    with pytest.raises(WorkError) as refused:
        source(fake_cq, tmp_path).capture("Seeds", SECRET)
    assert (refused.value.code, refused.value.message) == (code, said)


@pytest.mark.parametrize("text", ["## Design\nmine", "a\n\n##  Tasks\n- [ ] 1", "~~~\n## in\n~~~\n## out"])
def test_a_problem_that_opens_a_section_is_refused_before_any_write(fake_cq: FakeCq, tmp_path: Path, text: str) -> None:
    with pytest.raises(WorkRefusedError, match="starts with ##"):
        source(fake_cq, tmp_path).capture("Seeds", text)
    assert fake_cq.calls() == []


@pytest.mark.parametrize(("title", "problem", "field"), [(" ", "x", "title"), ("x", " \n", "problem"),
                                                         ("x", "<!-- later -->", "problem")])  # fmt: skip
def test_an_empty_field_is_named_before_any_write(
    fake_cq: FakeCq, tmp_path: Path, title: str, problem: str, field: str
) -> None:
    with pytest.raises(WorkRefusedError, match=f"The {field} is empty"):
        source(fake_cq, tmp_path).capture(title, problem)
    assert fake_cq.calls() == []


@pytest.mark.parametrize("body", ["", "Traceback of something", {"ok": True}])
def test_a_capture_whose_answer_is_lost_is_not_said_to_be_refused(
    fake_cq: FakeCq, tmp_path: Path, body: object
) -> None:
    fake_cq.reply("new", body)
    with pytest.raises(WorkUnknownError, match="not known whether this was written"):
        source(fake_cq, tmp_path).capture("Seeds", "Wet.")


def ready_reply(fake: FakeCq, *, ok: bool = True) -> None:
    """One spec with nothing in it but its title, which a launcher that knows no version of a text answers."""
    ready = {"ok": ok, "missing": [] if ok else ["Tasks"]}
    fake.reply("status 7", {**ENVELOPE, "id": 7, "title": "Seeds", "ready": ready})
    fake.reply("show 7", {"ok": True, "tasks": []})
    fake.reply("waiting", {"ok": True, "groups": []})


def test_approve_checks_the_ready_gate_first(fake_cq: FakeCq, tmp_path: Path) -> None:
    ready_reply(fake_cq, ok=False)
    work = source(fake_cq, tmp_path)
    with pytest.raises(WorkError) as err:
        work.approve("7", text_version(work.spec("7")))
    assert err.value.code == "work-not-ready"
    assert "Tasks" in err.value.message
    assert not any(a[0] == "record" for a in specs_args(fake_cq))


def test_approve_stamps_a_human_record(fake_cq: FakeCq, tmp_path: Path) -> None:
    ready_reply(fake_cq)
    fake_cq.reply("record", {"ok": True})
    work = source(fake_cq, tmp_path)
    assert work.approve("7", text_version(work.spec("7"))).ok
    record = next(a for a in specs_args(fake_cq) if a[0] == "record")
    assert record[:3] == ["record", "7", "approved"]
    assert "by=human" in record
    assert "--expect" not in record


def test_a_launcher_that_could_not_say_the_version_approves_nothing(fake_cq: FakeCq, tmp_path: Path) -> None:
    ready_reply(fake_cq)
    fake_cq.reply("waiting", {"ok": False, "code": "sp-git-unreachable", "message": "https://u:hunter2@host"}, code=2)
    work = source(fake_cq, tmp_path)
    with pytest.raises(WorkError) as err:
        work.approve("7", text_version(work.spec("7")))
    assert (err.value.code, err.value.message) == ("sp-git-unreachable", "")
    assert not any(a[0] == "record" for a in specs_args(fake_cq))


def test_a_section_that_was_not_read_approves_nothing(fake_cq: FakeCq, tmp_path: Path) -> None:
    ready_reply(fake_cq)
    work = source(fake_cq, tmp_path)
    shown = text_version(work.spec("7"))
    filled = [{"heading": "Design", "state": "filled"}]
    fake_cq.reply("status 7", {**ENVELOPE, "id": 7, "title": "Seeds", "ready": {"ok": True}, "sections": filled})
    work.forget()
    assert text_version(work.spec("7")) is None
    with pytest.raises(WorkRefusedError, match="could not be read, so nothing was approved"):
        work.approve("7", shown)
    assert not any(a[0] == "record" for a in specs_args(fake_cq))


def test_note_runs_discover(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply("discover", {"ok": True})
    assert source(fake_cq, tmp_path).note("7", "a finding").ok
    assert specs_args(fake_cq)[0][:3] == ["discover", "7", "a finding"]


def test_rank_writes_one_level_for_the_spec_that_moves(fake_cq: FakeCq, tmp_path: Path) -> None:
    rank_reply(fake_cq, {1: 1, 2: 2, 3: 3})
    fake_cq.reply("record", {"ok": True})
    with pytest.raises(WorkRefusedError, match="the ranking kept #3 where it was"):  # this one never moves anything
        source(fake_cq, tmp_path).rank("3", before="1")
    writes = [a for a in specs_args(fake_cq) if a[0] == "record"]
    assert [w[:5] for w in writes] == [["record", "3", "priority", "--set", "level=-9"]]


def test_a_move_cut_in_the_middle_says_how_much_was_written(fake_cq: FakeCq, tmp_path: Path) -> None:
    rows = [{"rank": n, "id": n, "group": [3], "priority": None} for n in (1, 2, 3)]
    fake_cq.reply("rank", {**ENVELOPE, "specs": rows})
    fake_cq.reply("list --full", {**ENVELOPE, "specs": []})
    fake_cq.reply("record 1 priority --set level=10", {"ok": True})
    fake_cq.reply("record", {"ok": False, "code": "sp-git-stale-write", "message": SECRET}, code=2)
    with pytest.raises(WorkRefusedError) as refused:
        source(fake_cq, tmp_path).rank("3", after="1")
    assert refused.value.message.startswith("Only 1 of 2 levels were written (sp-git-stale-write), so #3 may not be")
    assert SECRET not in refused.value.message


def test_rank_after_and_noop(fake_cq: FakeCq, tmp_path: Path) -> None:
    rank_reply(fake_cq, {1: 1, 2: 2, 3: 3})
    fake_cq.reply("record", {"ok": True})
    result = source(fake_cq, tmp_path).rank("2", after="1")
    assert result.detail["order"] == ["1", "2", "3"]
    assert result.detail["changed"] == []
    assert not [a for a in specs_args(fake_cq) if a[0] == "record"]


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({}, "work-bad-rank"),
        ({"before": "1", "after": "2"}, "work-bad-rank"),
        ({"before": "9"}, "work-unknown-spec"),
        ({"before": "3"}, "work-bad-rank"),
    ],
)
def test_rank_validates_input(fake_cq: FakeCq, tmp_path: Path, kwargs: dict[str, str], code: str) -> None:
    rank_reply(fake_cq, {1: 1, 2: 2, 3: 3})
    with pytest.raises(WorkError) as err:
        source(fake_cq, tmp_path).rank("3", **kwargs)
    assert err.value.code == code


@pytest.mark.parametrize("code", ["sp-stale-write", "sp-conflict", "sp-write-once", "sp-changed"])
def test_stale_writes_are_conflicts(fake_cq: FakeCq, tmp_path: Path, code: str) -> None:
    fake_cq.reply("discover", {"ok": False, "code": code, "message": "moved"}, code=2)
    with pytest.raises(WorkConflictError) as err:
        source(fake_cq, tmp_path).note("7", "x")
    assert err.value.code == code


def test_other_refusals_keep_their_code(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply("discover", {"ok": False, "code": "sp-not-found", "message": "no"}, code=2)
    with pytest.raises(WorkError) as err:
        source(fake_cq, tmp_path).note("7", "x")
    assert not isinstance(err.value, WorkConflictError)
    assert err.value.code == "sp-not-found"


def test_a_write_clears_the_read_cache(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply("activity", {**ENVELOPE, "events": []})
    fake_cq.reply("discover", {"ok": True})
    src = source(fake_cq, tmp_path)
    src.activity()
    src.activity()
    assert len(fake_cq.calls()) == 1
    src.note("7", "x")
    src.activity()
    assert len(fake_cq.calls()) == 3

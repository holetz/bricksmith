from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.portal.work.cli import QuenchingCliSource
from bricksmith.portal.work.source import WorkConflictError, WorkError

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
        {**ENVELOPE, "specs": [{"rank": r, "id": i, "stage": "ready"} for i, r in levels.items()]},
    )


def test_capture_creates_then_writes_the_problem(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply("new read-the-store --title Read the store", {"ok": True, "id": 42})
    fake_cq.reply("section 42 Problem --write", {"ok": True, "id": 42})
    result = source(fake_cq, tmp_path).capture("Read the store", "It is slow.")
    assert result.ok
    assert result.spec_id == "42"
    calls = fake_cq.calls()
    assert calls[1]["stdin"] == "It is slow.\n"


def test_approve_checks_the_ready_gate_first(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply("status 7", {**ENVELOPE, "id": 7, "ready": {"ok": False, "missing": ["Tasks"]}})
    fake_cq.reply("show 7", {"ok": True, "tasks": []})
    with pytest.raises(WorkError) as err:
        source(fake_cq, tmp_path).approve("7")
    assert err.value.code == "work-not-ready"
    assert "Tasks" in err.value.message
    assert not any(a[0] == "record" for a in specs_args(fake_cq))


def test_approve_stamps_a_human_record(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply("status 7", {**ENVELOPE, "id": 7, "ready": {"ok": True, "missing": []}})
    fake_cq.reply("show 7", {"ok": True, "tasks": []})
    fake_cq.reply("record 7 approved", {"ok": True})
    # the fake matches on the verb alone for the --set arguments
    fake_cq.reply("record", {"ok": True})
    assert source(fake_cq, tmp_path).approve("7").ok
    record = next(a for a in specs_args(fake_cq) if a[0] == "record")
    assert record[:3] == ["record", "7", "approved"]
    assert "by=human" in record


def test_note_runs_discover(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply("discover", {"ok": True})
    assert source(fake_cq, tmp_path).note("7", "a finding").ok
    assert specs_args(fake_cq)[0][:3] == ["discover", "7", "a finding"]


def test_rank_changes_only_priority_levels(fake_cq: FakeCq, tmp_path: Path) -> None:
    rank_reply(fake_cq, {1: 1, 2: 2, 3: 3})
    fake_cq.reply("record", {"ok": True})
    result = source(fake_cq, tmp_path).rank("3", before="1")
    assert result.detail["order"] == ["3", "1", "2"]
    writes = [a for a in specs_args(fake_cq) if a[0] == "record"]
    assert writes
    assert all(w[2] == "priority" and w[3] == "--set" and w[4].startswith("level=") for w in writes)
    assert {w[1] for w in writes} == {"1", "2", "3"}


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

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.portal.work.cli import QuenchingCliSource, resolve_launcher
from bricksmith.portal.work.source import WorkError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from tests.fixtures.portal_work import FakeCq

ENVELOPE = {"schema": "management/v1", "version": "1.8.0", "ok": True}

LIST = {
    **ENVELOPE,
    "kind": "specList",
    "specs": [
        {
            "id": 5,
            "title": "Epic",
            "phase": "plans",
            "records": {"approved": None},
            "epic": None,
            "workItemType": "epic",
            "claim": None,
        },
        {
            "id": 7,
            "title": "Child",
            "phase": "plans",
            "records": {"priority": {"level": 1}, "approved": None},
            "epic": 5,
            "workItemType": None,
            "claim": None,
        },
        {"id": 8, "title": "Waiting", "phase": "plans", "records": {}, "epic": 5, "workItemType": None, "claim": None},
    ],
}
RANK = {
    **ENVELOPE,
    "kind": "rankList",
    "specs": [
        {"rank": 1, "id": 7, "stage": "executing"},
        {"rank": 2, "id": 8, "stage": "ready"},
    ],
}


def source(fake: FakeCq, tmp_path: Path, **kw: object) -> QuenchingCliSource:
    return QuenchingCliSource(tmp_path, launcher=fake.launcher, **kw)  # type: ignore[arg-type]


COUNTS = {
    "specs": [{"id": n, "tasks": {"checked": 0, "blocked": 0, "total": 1}} for n in (5, 7, 8)],
}


def test_resolve_launcher_prefers_override(tmp_path: Path) -> None:
    assert resolve_launcher(tmp_path, {"QUENCHING_CQ": "/x/cq"}) == ["/x/cq"]
    assert resolve_launcher(tmp_path, {}) is None
    script = tmp_path / ".agents/quenching/bin" / ("cq.cmd" if os.name == "nt" else "cq")
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\n")
    got = resolve_launcher(tmp_path, {})
    assert got is not None
    assert got[-1] == str(script)
    if os.name != "nt":
        assert got[0] == sys.executable  # not executable: run through the interpreter


def test_no_launcher_is_a_work_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("QUENCHING_CQ", raising=False)
    with pytest.raises(WorkError) as err:
        QuenchingCliSource(tmp_path, launcher=None)
    assert err.value.code == "work-no-launcher"


def test_specs_merge_list_and_rank(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply("list --full", LIST)
    fake_cq.reply("rank", RANK)
    specs = {s.id: s for s in source(fake_cq, tmp_path).specs()}
    assert specs["5"].is_epic
    assert specs["7"].epic == "5"
    assert specs["7"].rank == 1
    assert specs["7"].stage == "executing"
    assert specs["8"].stage == "ready"
    assert [s.id for s in source(fake_cq, tmp_path).epics()] == ["5"]
    argv = fake_cq.calls()[0]["argv"]
    assert isinstance(argv, list)
    assert "--contract" in argv
    assert "management/v1" in argv


def test_waiting_lists_ready_unapproved(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply("list --full", LIST)
    fake_cq.reply("rank", RANK)
    waiting = source(fake_cq, tmp_path).waiting()
    assert [(w.spec, w.kind) for w in waiting] == [("8", "approval")]


def test_spec_detail_reads_status_and_show(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply(
        "status 7",
        {
            **ENVELOPE,
            "id": 7,
            "title": "Child",
            "phase": "plans",
            "stage": "ready",
            "records": {"approved": {"by": "human"}, "pr": None},
            "ready": {"ok": True, "missing": []},
            "sections": [{"heading": "Problem", "state": "filled"}],
        },
    )
    fake_cq.reply(
        "show 7",
        {
            "ok": True,
            "tasks": [
                {"id": "1.1", "state": "x", "text": "1.1 done"},
                {"id": "1.2", "state": " ", "text": "1.2 open"},
            ],
        },
    )
    fake_cq.reply("section 7 Problem", {"ok": True, "sections": [{"heading": "Problem", "body": "\nThe *why*.\n"}]})
    detail = source(fake_cq, tmp_path).spec("7")
    assert detail.ready
    assert detail.approved
    assert detail.sections == {"Problem": "filled"}
    assert [t.checked for t in detail.tasks] == [True, False]
    assert detail.summary.records == ("approved",)
    assert detail.bodies == {"Problem": "The *why*."}
    assert detail.record_values == {"approved": {"by": "human"}}


def test_spec_detail_names_the_sections_it_could_not_read(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply(
        "status 7",
        {
            **ENVELOPE, "id": 7, "title": "Child", "owner": "bo", "claim": "ci-host",
            "records": {"priority": {"complexity": "low"}},
            "sections": [{"heading": "Problem", "state": "filled"}, {"heading": "Risks", "state": "absent"}],
        },
    )  # fmt: skip
    fake_cq.reply("show 7", {"ok": True, "tasks": []})
    fake_cq.reply("section 7 Problem", {"ok": False, "code": "sp-usage"}, code=2)
    detail = source(fake_cq, tmp_path).spec("7")
    assert detail.bodies == {}
    assert detail.unread == {"Problem": "sp-usage"}  # the absent section was never asked for
    assert (detail.summary.complexity, detail.summary.assignee, detail.summary.claim) == ("low", "bo", "ci-host")


def test_a_lease_reads_as_its_holder_and_a_level_as_an_epic(fake_cq: FakeCq, tmp_path: Path) -> None:
    lease = {"holder": "4f2a:ses_1", "label": None, "expires": "2026-01-01T00:00:00Z", "mine": True, "live": True}
    row = {**LIST["specs"][1], "level": "story"}
    rows = [
        {**row, "id": 1, "claim": lease},
        {**row, "id": 2, "claim": {**lease, "label": "ana"}},
        {**row, "id": 3, "claim": {**lease, "live": False}},
        {**row, "id": 4, "level": "epic"},
    ]
    fake_cq.reply("list --full", {**LIST, "specs": rows})
    fake_cq.reply("rank", RANK)
    specs = source(fake_cq, tmp_path).specs()
    assert [s.claim for s in specs] == ["4f2a", "ana", None, None]
    assert [s.id for s in specs if s.is_epic] == ["4"]


def test_list_rows_carry_complexity_from_the_ranking_and_people_and_tags_when_present(
    fake_cq: FakeCq, tmp_path: Path
) -> None:
    rows = {**LIST, "specs": [{**LIST["specs"][1], "assignees": ["cy", "di"], "tags": "portal, ui"}]}
    fake_cq.reply("list --full", rows)
    fake_cq.reply(
        "rank", {**RANK, "specs": [{"rank": 1, "id": 7, "stage": "executing", "priority": {"complexity": "high"}}]}
    )
    (child,) = source(fake_cq, tmp_path).specs()
    assert (child.complexity, child.assignee, child.tags) == ("high", "cy", ("portal", "ui"))


def test_a_row_without_a_date_keeps_the_age_the_launcher_sent(fake_cq: FakeCq, tmp_path: Path) -> None:
    dates = {"5": "1999-01-01", "7": None, "8": "soon", "9": "2999-01-01"}
    rows = [{**LIST["specs"][1], "id": int(i), "date": value} for i, value in dates.items()]
    fake_cq.reply("list --full", {**LIST, "specs": rows})
    sent = [{"rank": n, "id": int(i), "service": {"ageDays": 4}} for n, i in enumerate(dates, 1)]
    fake_cq.reply("rank", {**RANK, "specs": sent})
    ages = {s.id: s.age_days for s in source(fake_cq, tmp_path).specs()}
    assert (ages["5"] or 0) > 9000  # counted from its date, whatever was sent
    assert (ages["7"], ages["8"], ages["9"]) == (4, 4, 0)


def test_an_approved_record_is_read_from_the_listing_and_an_empty_one_is_not(fake_cq: FakeCq, tmp_path: Path) -> None:
    row = {**LIST["specs"][2], "records": {"approved": {"by": "human"}, "pr": None}}
    fake_cq.reply("list --full", {**LIST, "specs": [row]})
    fake_cq.reply("rank", RANK)
    work = source(fake_cq, tmp_path)
    assert [s.records for s in work.specs()] == [("spec:approved",)]
    assert work.waiting() == []


def test_epic_composition(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply(
        "status 5",
        {
            **ENVELOPE,
            "id": 5,
            "title": "Epic",
            "stage": "designed",
            "composition": {
                "progress": {"done": 1, "total": 2, "blocked": 0, "ready": 1},
                "groups": [{"group": 1, "title": "1. First"}],
                "items": [
                    {
                        "label": "S1",
                        "title": "A",
                        "spec": "7",
                        "group": 1,
                        "status": "done",
                        "after": [],
                        "waitingOn": [],
                        "stage": "archive",
                    },
                    {
                        "label": "S2",
                        "title": "B",
                        "spec": "8",
                        "group": 1,
                        "status": "ready",
                        "after": ["S1"],
                        "waitingOn": ["S1"],
                        "stage": "ready",
                    },
                ],
                "criticalPath": ["S1", "S2"],
            },
        },
    )
    epic = source(fake_cq, tmp_path).epic("5")
    assert epic.progress.done == 1
    assert epic.progress.total == 2
    assert epic.groups == ("1. First",)
    assert epic.members[1].after == ("S1",)
    assert epic.members[1].waiting_on == ("S1",)
    assert epic.critical_path == ("S1", "S2")


def test_epic_of_a_plain_spec_is_refused(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply("status 7", {**ENVELOPE, "id": 7, "title": "x"})
    with pytest.raises(WorkError) as err:
        source(fake_cq, tmp_path).epic("7")
    assert err.value.code == "work-not-epic"


def test_schedule_and_activity(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply(
        "schedule",
        {
            "ok": True,
            "criticalPath": ["7"],
            "nodes": [
                {
                    "id": "7",
                    "title": "Seven",
                    "phase": "plans",
                    "start": "2026-01-01",
                    "target": "2026-02-01",
                    "end": None,
                    "dependsOn": [3, 4],
                    "slipDays": 5,
                },
            ],
        },
    )
    fake_cq.reply(
        "activity",
        {
            **ENVELOPE,
            "events": [
                {
                    "id": "e1",
                    "at": "2026-01-01T00:00:00Z",
                    "kind": "record",
                    "spec": 7,
                    "actor": None,
                    "fields": ["branch"],
                },
            ],
        },
    )
    src = source(fake_cq, tmp_path)
    sched = src.schedule()
    assert sched.nodes[0].critical
    assert sched.nodes[0].start == "2026-01-01"
    node = sched.nodes[0]
    assert (node.title, node.phase, node.depends_on, node.slip_days) == ("Seven", "plans", ("3", "4"), 5)
    ev = src.activity()[0]
    assert (ev.spec, ev.kind, ev.fields) == ("7", "record", ("branch",))
    assert "--contract" not in fake_cq.calls()[0]["argv"]  # schedule has no envelope flag


def _node(spec_id: str, **more: object) -> dict[str, object]:
    return {"id": spec_id, "title": f"Spec {spec_id}", "phase": "plans", "dependsOn": [], "slipDays": 0, **more}


def test_the_schedule_holds_every_open_spec_and_the_path_of_the_linked_ones(fake_cq: FakeCq, tmp_path: Path) -> None:
    linked = [_node("1", phase="archive", end="2026-01-09"), _node("2", target="2026-02-01", dependsOn=["1"])]
    alone = [_node("3", target="2026-05-01"), _node("4"), _node("5", phase="archive", target="2026-09-01")]
    fake_cq.reply("schedule", {"ok": True, "criticalPath": ["1", "2"], "nodes": linked})
    fake_cq.reply("schedule --all", {"ok": True, "criticalPath": ["5"], "nodes": [*linked, *alone]})
    found = source(fake_cq, tmp_path).schedule()
    assert [n.id for n in found.nodes] == ["1", "2", "3", "4"]  # an archived spec only where an open one needs it
    assert found.critical_path == ("1", "2")
    assert [n.id for n in found.nodes if n.critical] == ["1", "2"]
    assert found.unread == ""


def test_unknown_envelope_version_is_refused(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply("rank", {**RANK, "version": "2.0.0"})
    fake_cq.reply("list --full", LIST)
    with pytest.raises(WorkError) as err:
        source(fake_cq, tmp_path).specs()
    assert err.value.code == "work-contract-version"


def test_a_refused_read_keeps_the_cli_code_alone(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply("status 9", {"ok": False, "code": "sp-not-found", "message": "no 9"}, code=2)
    with pytest.raises(WorkError) as err:
        source(fake_cq, tmp_path).spec("9")
    assert err.value.code == "sp-not-found"
    assert err.value.message == ""


def test_timeout_and_output_cap(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply("rank", RANK, sleep=2)
    with pytest.raises(WorkError) as err:
        source(fake_cq, tmp_path, timeout=0.3).waiting()
    assert err.value.code == "work-timeout"
    fake_cq.reply("rank", RANK)
    fake_cq.reply("list --full", LIST)
    with pytest.raises(WorkError) as err:
        source(fake_cq, tmp_path, output_cap=10).specs()
    assert err.value.code == "work-output-too-large"


def test_bad_json_is_reported(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply("rank", "not json")
    fake_cq.reply("list --full", LIST)
    with pytest.raises(WorkError) as err:
        source(fake_cq, tmp_path).specs()
    assert err.value.code == "work-bad-json"


def test_cache_hits_within_ttl_and_expires(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply("rank", RANK)
    fake_cq.reply("list --full", LIST)
    fake_cq.reply("status", COUNTS)
    now = [0.0]
    src = source(fake_cq, tmp_path, ttl=5, clock=lambda: now[0])
    src.specs()
    src.specs()
    assert len(fake_cq.calls()) == 4  # list, rank and two counting calls, once
    now[0] = 10
    src.specs()
    assert len(fake_cq.calls()) == 8


def test_cache_invalidates_when_the_store_ref_moves(
    fake_cq: FakeCq, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_cq.reply("rank", RANK)
    fake_cq.reply("list --full", LIST)
    fake_cq.reply("status", COUNTS)
    src = source(fake_cq, tmp_path, ttl=1000)
    ref = ["a"]
    monkeypatch.setattr(src, "_store_ref", lambda: ref[0])
    src.specs()
    src.specs()
    assert len(fake_cq.calls()) == 4
    ref[0] = "b"
    src.specs()
    assert len(fake_cq.calls()) == 8


def test_an_answer_asked_before_the_cache_was_dropped_is_not_kept(fake_cq: FakeCq, tmp_path: Path) -> None:
    fake_cq.reply("rank", RANK)
    fake_cq.reply("list --full", LIST)
    fake_cq.reply("status", COUNTS)
    work = source(fake_cq, tmp_path, clock=lambda: 0.0)
    run = work._run  # noqa: SLF001

    def slow(args: Sequence[str], stdin: str | None = None) -> tuple[int, Any]:
        found = run(args, stdin)
        work.forget()  # a person reads again while the launcher still answers
        return found

    work._run = slow  # type: ignore[method-assign]  # noqa: SLF001
    work.specs()
    work._run = run  # type: ignore[method-assign]  # noqa: SLF001
    before = len(fake_cq.calls())
    work.specs()
    assert len(fake_cq.calls()) == before + 4
    work.specs()
    assert len(fake_cq.calls()) == before + 4

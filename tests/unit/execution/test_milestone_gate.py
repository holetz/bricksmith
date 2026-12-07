"""A queue or a run that requires milestones refuses to open without them, naming every missing one."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.execute import run_plan
from bricksmith.runner.milestones import MemoryMilestoneLedger, MilestoneGate, MilestonesMissingError, declare, undo
from bricksmith.runner.queue import PENDING, MemoryQueueStore, freeze_plan
from bricksmith.runner.report import NOT_RUN, SUCCEEDED
from tests.unit.execution.test_task_queue import CTX, plan_of, task_file, tid, write_project

if TYPE_CHECKING:
    from pathlib import Path

PERIOD = "2026-11"
REQUIRED = ("inputs-ready", "reviewed")


def gate(ledger: MemoryMilestoneLedger) -> MilestoneGate:
    return MilestoneGate(ledger, PERIOD, REQUIRED)


def stand(ledger: MemoryMilestoneLedger, *milestones: str) -> None:
    for milestone in milestones:
        declare(ledger, PERIOD, milestone, author="ana", evidence="checked", apply=True)


def runs(root: Path) -> list[str]:
    log = root / "runs.log"
    return log.read_text(encoding="utf-8").split() if log.exists() else []


def test_a_queue_with_a_missing_milestone_refuses_to_open_and_writes_no_row(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a")})
    ledger, store = MemoryMilestoneLedger(), MemoryQueueStore()
    stand(ledger, "inputs-ready")

    with pytest.raises(MilestonesMissingError) as raised:
        freeze_plan(plan_of(root), store, "run-1", milestones=gate(ledger))

    assert raised.value.missing == ("reviewed",)
    assert store.rows("run-1") == []


def test_a_queue_opens_when_every_milestone_stands(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a")})
    ledger, store = MemoryMilestoneLedger(), MemoryQueueStore()
    stand(ledger, *REQUIRED)

    rows = freeze_plan(plan_of(root), store, "run-1", milestones=gate(ledger))

    assert [(r.task_id, r.state) for r in rows] == [(tid("a"), PENDING)]


def test_a_restart_of_an_open_queue_does_not_check_again(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a")})
    ledger, store = MemoryMilestoneLedger(), MemoryQueueStore()
    stand(ledger, *REQUIRED)
    plan = plan_of(root)
    freeze_plan(plan, store, "run-1", milestones=gate(ledger))
    undo(ledger, PERIOD, "reviewed", author="bia", reason="reopened review", apply=True)

    rows = freeze_plan(plan, store, "run-1", milestones=gate(ledger))

    assert [r.task_id for r in rows] == [tid("a")]


def test_an_undone_milestone_stops_counting_for_a_new_queue(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a")})
    ledger = MemoryMilestoneLedger()
    stand(ledger, *REQUIRED)
    undo(ledger, PERIOD, "inputs-ready", author="bia", reason="late file", apply=True)

    with pytest.raises(MilestonesMissingError, match="inputs-ready"):
        freeze_plan(plan_of(root), MemoryQueueStore(), "run-2", milestones=gate(ledger))


def test_a_run_with_a_missing_milestone_runs_no_task(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a")})
    ledger = MemoryMilestoneLedger()

    with pytest.raises(MilestonesMissingError) as raised:
        run_plan(
            plan_of(root), project_root=root, execution=CTX, table_io=InMemoryTableIO(), revision="t",
            milestones=gate(ledger),
        )  # fmt: skip

    assert raised.value.missing == REQUIRED
    assert runs(root) == []


def test_a_run_starts_when_every_milestone_stands(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a")})
    ledger = MemoryMilestoneLedger()
    stand(ledger, *REQUIRED)

    report = run_plan(
        plan_of(root), project_root=root, execution=CTX, table_io=InMemoryTableIO(), revision="t",
        milestones=gate(ledger),
    )  # fmt: skip

    assert [r.state for r in report.results] == [SUCCEEDED]
    assert runs(root) == ["a"]


def test_a_dry_run_is_not_gated(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a")})

    report = run_plan(
        plan_of(root), project_root=root, execution=CTX, table_io=InMemoryTableIO(), dry_run=True,
        milestones=gate(MemoryMilestoneLedger()),
    )  # fmt: skip

    assert [r.state for r in report.results] == [NOT_RUN]

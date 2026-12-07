"""A queue records the code revision it opened with; a worker on another revision follows the declared policy."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.runner.queue import MemoryQueueStore, freeze_plan
from tests.unit.execution.test_task_queue import diamond, plan_of

if TYPE_CHECKING:
    from pathlib import Path


# --- recording the opening revision ------------------------------------------------------------------------------


def test_freeze_stamps_the_opening_revision_on_every_row(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path))

    rows = freeze_plan(plan, MemoryQueueStore(), "run-1", revision="v1")

    assert {r.revision for r in rows} == {"v1"}


def test_a_restart_keeps_the_revision_the_queue_opened_with(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path))
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1", revision="v1")

    rows = freeze_plan(plan, store, "run-1", revision="v2")

    assert {r.revision for r in rows} == {"v1"}


def test_a_queue_frozen_without_a_revision_leaves_it_unrecorded(tmp_path: Path) -> None:
    rows = freeze_plan(plan_of(diamond(tmp_path)), MemoryQueueStore(), "run-1")

    assert {r.revision for r in rows} == {""}

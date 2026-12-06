"""The durable task queue on the in-process store: freezing a plan, compare-and-set claims, fences and reports."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import PlanError, ValidationError
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner.queue import (
    BLOCKED,
    CLAIMED,
    PENDING,
    SKIPPED,
    SUCCEEDED,
    MemoryQueueStore,
    freeze_plan,
    queue_report,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from bricksmith.plan import Plan

CTX = ExecutionContext(environment="test", parameters={})
HEADER = "import time\nfrom bricksmith.tasks import Task\n"


def tid(name: str) -> str:
    return f"main.flow.{name}"


def task_file(name: str, *reads: str, pause: float = 0.0, fail: bool = False) -> str:
    lines = [f"class {name.title()}(Task):", f"    outputs = '{name}_t'"]
    if reads:
        lines.append(f"    reads = {[f'{r}_t' for r in reads]!r}")
    lines += ["", "    def run(self, ctx):"]
    lines += [f"        ctx.read('{r}_t')" for r in reads]
    lines.append(f"        time.sleep({pause})")
    if fail:
        lines.append(f"        raise RuntimeError('{name} broke')")
    lines += [f"        ctx.write('{name}_t', 1)", ""]
    return "\n".join(lines)


def write_project(root: Path, files: Mapping[str, str]) -> Path:
    for name, text in files.items():
        path = root / "catalogs" / "main" / "flow" / f"{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(HEADER + textwrap.dedent(text), encoding="utf-8")
    return root


def diamond(root: Path, *, fail: str = "", pause: float = 0.0) -> Path:
    """Tasks a -> (b, c) -> d."""
    return write_project(root, {
        "a": task_file("a", pause=pause, fail=fail == "a"),
        "b": task_file("b", "a", pause=pause, fail=fail == "b"),
        "c": task_file("c", "a", pause=pause, fail=fail == "c"),
        "d": task_file("d", "b", "c", pause=pause, fail=fail == "d"),
    })  # fmt: skip


def plan_of(root: Path, **selection: object) -> Plan:
    return build_plan(load_graph(root, context=CTX), **selection)  # type: ignore[arg-type]


# --- freezing ----------------------------------------------------------------------------------------------------


def test_freeze_writes_one_pending_row_per_entry_in_plan_order(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path))
    store = MemoryQueueStore()

    rows = freeze_plan(plan, store, "run-1")

    assert [r.task_id for r in rows] == [e.task_id for e in plan.entries]
    assert {r.state for r in rows} == {PENDING}
    assert {r.plan_fingerprint for r in rows} == {plan.fingerprint}
    by_id = {r.task_id: r for r in rows}
    assert set(by_id[tid("d")].depends_on) == {tid("b"), tid("c")}
    assert by_id[tid("a")].depends_on == ()
    assert {r.priority for r in rows} == {0.0}


def test_freeze_gives_each_row_its_longest_remaining_path(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path))
    durations = {tid("a"): 1.0, tid("b"): 5.0, tid("c"): 2.0, tid("d"): 1.0}

    rows = {r.task_id: r.priority for r in freeze_plan(plan, MemoryQueueStore(), "run-1", durations=durations)}

    assert rows == {tid("a"): 7.0, tid("b"): 6.0, tid("c"): 3.0, tid("d"): 1.0}


def test_freeze_again_keeps_the_stored_rows(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path))
    store = MemoryQueueStore()
    first = freeze_plan(plan, store, "run-1")
    store.settle(first[0], state=BLOCKED, result="", now=1.0)

    again = freeze_plan(plan, store, "run-1")

    assert again[0].state == BLOCKED
    assert len(again) == len(first)


def test_freeze_refuses_another_plan_under_the_same_run_id(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path))
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1")

    with pytest.raises(PlanError, match="another plan"):
        freeze_plan(plan_of(tmp_path, roots=[tid("b")]), store, "run-1")


def test_freeze_refuses_a_blank_run_id(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="run id"):
        freeze_plan(plan_of(diamond(tmp_path)), MemoryQueueStore(), " ")


def test_a_skipped_entry_is_frozen_skipped_with_its_result(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path), done=[tid("a")])
    skipped = [e.task_id for e in plan.entries if e.action != "run"]
    assert skipped, "the selection must skip an entry"

    rows = {r.task_id: r for r in freeze_plan(plan, MemoryQueueStore(), "run-1")}

    for task_id in skipped:
        assert rows[task_id].state == SKIPPED
        assert json.loads(rows[task_id].result)["state"] == SKIPPED


# --- the store's compare-and-set ---------------------------------------------------------------------------------


def test_only_one_of_two_claims_on_a_pending_row_wins(tmp_path: Path) -> None:
    store = MemoryQueueStore()
    row = freeze_plan(plan_of(diamond(tmp_path)), store, "run-1")[0]

    store.claim(row, now=10.0, owner="w1", fence="t1", lease_until=20.0)
    store.claim(row, now=11.0, owner="w2", fence="t2", lease_until=21.0)

    stored = store.rows("run-1")[0]
    assert (stored.state, stored.owner, stored.token, stored.claims) == (CLAIMED, "w1", "t1", 1)


def test_an_expired_lease_is_claimed_again_and_fences_the_old_token(tmp_path: Path) -> None:
    store = MemoryQueueStore()
    row = freeze_plan(plan_of(diamond(tmp_path)), store, "run-1")[0]
    store.claim(row, now=10.0, owner="w1", fence="t1", lease_until=20.0)

    store.claim(row, now=25.0, owner="w2", fence="t2", lease_until=35.0)
    store.renew(row, fence="t1", lease_until=99.0, now=26.0)
    store.finish(row, fence="t1", state=SUCCEEDED, result="stale", now=27.0)

    stored = store.rows("run-1")[0]
    assert (stored.state, stored.token, stored.lease_until, stored.claims) == (CLAIMED, "t2", 35.0, 2)
    store.finish(row, fence="t2", state=SUCCEEDED, result="fresh", now=28.0)
    assert (store.rows("run-1")[0].state, store.rows("run-1")[0].result) == (SUCCEEDED, "fresh")


def test_settle_only_changes_a_pending_row(tmp_path: Path) -> None:
    store = MemoryQueueStore()
    rows = freeze_plan(plan_of(diamond(tmp_path)), store, "run-1")
    store.claim(rows[0], now=1.0, owner="w1", fence="t1", lease_until=9.0)

    store.settle(rows[0], state=BLOCKED, result="", now=2.0)
    store.settle(rows[1], state=BLOCKED, result="", now=2.0)

    assert [r.state for r in store.rows("run-1")][:2] == [CLAIMED, BLOCKED]


# --- the report --------------------------------------------------------------------------------------------------


def test_the_report_reads_finished_rows_and_marks_the_rest_not_run(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path))
    store = MemoryQueueStore()
    rows = freeze_plan(plan, store, "run-1")
    store.claim(rows[0], now=1.0, owner="w1", fence="t1", lease_until=9.0)
    done = {"task_id": rows[0].task_id, "state": SUCCEEDED, "reason": "", "attempts": 1, "error": None}
    result = json.dumps({**done, "blocked_by": [], "writes": [], "seconds": 0.5})
    store.finish(rows[0], fence="t1", state=SUCCEEDED, result=result, now=2.0)

    report = queue_report(plan, store, "run-1")

    assert report.plan_fingerprint == plan.fingerprint
    assert report.results[0].state == SUCCEEDED
    assert report.results[0].seconds == 0.5
    assert {r.state for r in report.results[1:]} == {"not-run"}

"""The durable task queue on the in-process store: freezing a plan, compare-and-set claims, fences and reports."""

from __future__ import annotations

import json
import textwrap
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import PlanError, ValidationError
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, TaskResult
from bricksmith.runner.loader import load_task_class
from bricksmith.runner.queue import (
    BLOCKED,
    CLAIMED,
    EXCLUDED,
    FAILED,
    OUTSIDE,
    PENDING,
    QUEUE,
    SKIPPED,
    SUCCEEDED,
    MemoryQueueStore,
    QueueRow,
    WorkerSummary,
    freeze_plan,
    queue_report,
    run_worker,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from bricksmith.plan import Plan
    from bricksmith.runner.queue import QueueStore

CTX = ExecutionContext(environment="test", parameters={})
HEADER = "import time\nfrom pathlib import Path\nfrom bricksmith.tasks import Task\n"
LOG = "Path(__file__).parents[3].joinpath('runs.log')"


def tid(name: str) -> str:
    return f"main.flow.{name}"


def task_file(name: str, *reads: str, pause: float = 0.0, fail: bool = False) -> str:
    lines = [f"class {name.title()}(Task):", f"    outputs = '{name}_t'"]
    if reads:
        lines.append(f"    reads = {[f'{r}_t' for r in reads]!r}")
    lines += ["", "    def run(self, ctx):"]
    lines += [f"        ctx.read('{r}_t')" for r in reads]
    lines.append(f"        with {LOG}.open('a') as log:")
    lines.append(f"            log.write('{name}\\n')")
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


def test_freeze_records_the_open_time_and_the_queue_origin(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path))
    before = time.time()

    stamped = freeze_plan(plan, MemoryQueueStore(), "run-1", now=42.0)
    clocked = freeze_plan(plan, MemoryQueueStore(), "run-1")

    assert {(r.opened, r.origin) for r in stamped} == {(42.0, QUEUE)}
    assert all(before <= r.opened <= time.time() for r in clocked)


def test_a_mark_applies_only_while_the_row_is_as_it_was_read(tmp_path: Path) -> None:
    store = MemoryQueueStore()
    rows = freeze_plan(plan_of(diamond(tmp_path)), store, "run-1", now=1.0)
    read = rows[0]

    store.mark(read, changes={"state": SUCCEEDED, "origin": OUTSIDE, "result": "done"}, now=5.0)
    store.mark(read, changes={"state": SKIPPED, "origin": EXCLUDED}, now=6.0)

    stored = store.rows("run-1")[0]
    assert (stored.state, stored.origin, stored.result, stored.updated) == (SUCCEEDED, OUTSIDE, "done", 5.0)


def test_a_mark_never_changes_a_row_claimed_since_it_was_read(tmp_path: Path) -> None:
    store = MemoryQueueStore()
    read = freeze_plan(plan_of(diamond(tmp_path)), store, "run-1", now=1.0)[0]
    store.claim(read, now=2.0, owner="w1", fence="t1", lease_until=9.0)

    store.mark(read, changes={"state": SUCCEEDED, "origin": OUTSIDE}, now=3.0)

    assert (store.rows("run-1")[0].state, store.rows("run-1")[0].origin) == (CLAIMED, QUEUE)


def test_a_mark_refuses_a_field_it_may_not_change(tmp_path: Path) -> None:
    store = MemoryQueueStore()
    read = freeze_plan(plan_of(diamond(tmp_path)), store, "run-1")[0]

    with pytest.raises(ValidationError, match="depends_on"):
        store.mark(read, changes={"depends_on": ()}, now=1.0)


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


def test_the_report_carries_a_marked_origin(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path))
    store = MemoryQueueStore()
    read = freeze_plan(plan, store, "run-1", now=1.0)[0]
    result = json.dumps(TaskResult(read.task_id, SUCCEEDED, "written by hand").to_dict())
    store.mark(read, changes={"state": SUCCEEDED, "origin": OUTSIDE, "result": result}, now=2.0)

    report = queue_report(plan, store, "run-1")

    assert report.results[0].origin == OUTSIDE
    assert report.to_dict()["results"][0]["origin"] == OUTSIDE  # type: ignore[index]
    assert type(report).from_dict(report.to_dict()).results[0].origin == OUTSIDE
    assert "origin" not in report.results[1].to_dict()


# --- workers -----------------------------------------------------------------------------------------------------


def runs(root: Path) -> list[str]:
    log = root / "runs.log"
    return log.read_text(encoding="utf-8").split() if log.exists() else []


def work(plan: Plan, store: QueueStore, root: Path, io: InMemoryTableIO, **options: object) -> WorkerSummary:
    settings: dict[str, object] = {"poll_seconds": 0.01, "loader": load_task_class, "revision": "test", **options}
    return run_worker(plan, store, run_id="run-1", project_root=root, execution=CTX, table_io=io, **settings)  # type: ignore[arg-type]


def in_threads(*calls: object) -> list[WorkerSummary]:
    found: list[WorkerSummary] = []
    errors: list[BaseException] = []

    def target(call: object) -> None:
        try:
            found.append(call())  # type: ignore[operator]
        except BaseException as error:  # noqa: BLE001 - surfaced by the test
            errors.append(error)

    threads = [threading.Thread(target=target, args=(c,)) for c in calls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not errors, errors
    return found


def test_two_workers_run_every_task_exactly_once_in_dependency_order(tmp_path: Path) -> None:
    root = diamond(tmp_path, pause=0.05)
    plan = plan_of(root)
    store, io = MemoryQueueStore(), InMemoryTableIO()
    freeze_plan(plan, store, "run-1")

    summaries = in_threads(*[lambda w=w: work(plan, store, root, io, worker_id=w) for w in ("w1", "w2")])

    executed = runs(root)
    assert sorted(executed) == ["a", "b", "c", "d"]
    assert executed[0] == "a"
    assert executed[-1] == "d"
    assert sorted(t for s in summaries for t in s.ran) == sorted(e.task_id for e in plan.entries)
    assert {r.state for r in store.rows("run-1")} == {SUCCEEDED}
    assert {r.claims for r in store.rows("run-1")} == {1}
    assert queue_report(plan, store, "run-1").ok


def test_a_failed_task_blocks_its_dependents_and_spares_the_others(tmp_path: Path) -> None:
    root = diamond(tmp_path, fail="b")
    plan = plan_of(root)
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1")

    work(plan, store, root, InMemoryTableIO())

    report = queue_report(plan, store, "run-1")
    states = {r.task_id: r.state for r in report.results}
    assert states == {tid("a"): SUCCEEDED, tid("b"): FAILED, tid("c"): SUCCEEDED, tid("d"): BLOCKED}
    assert report.results[3].blocked_by == (tid("b"),)
    assert "d" not in runs(root)


@dataclass
class FakeClock:
    now: float = 0.0

    def __call__(self) -> float:
        return self.now

    def wait(self, seconds: float) -> None:
        self.now += seconds


def test_a_task_claimed_by_a_vanished_worker_is_reclaimed_after_its_lease(tmp_path: Path) -> None:
    root = diamond(tmp_path)
    plan = plan_of(root)
    store = MemoryQueueStore()
    first = freeze_plan(plan, store, "run-1")[0]
    store.claim(first, now=0.0, owner="vanished", fence="old", lease_until=30.0)
    clock = FakeClock()

    summary = work(plan, store, root, InMemoryTableIO(), clock=clock, wait=clock.wait, poll_seconds=5.0)

    assert clock.now > 30.0, "the claim must wait for the lease to expire"
    assert runs(root).count("a") == 1
    assert tid("a") in summary.ran
    store.finish(first, fence="old", state=FAILED, result="late", now=clock.now)
    row = store.rows("run-1")[0]
    assert (row.state, row.claims, row.owner) == (SUCCEEDED, 2, summary.worker_id)


def test_the_heartbeat_keeps_a_long_task_from_being_reclaimed(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a", pause=0.8)})
    plan = plan_of(root)
    store, io = MemoryQueueStore(), InMemoryTableIO()
    freeze_plan(plan, store, "run-1")

    def late() -> WorkerSummary:
        time.sleep(0.1)
        return work(plan, store, root, io, worker_id="late", lease_seconds=0.2)

    in_threads(lambda: work(plan, store, root, io, worker_id="early", lease_seconds=0.2), late)

    assert runs(root) == ["a"]
    assert store.rows("run-1")[0].claims == 1


class SilentRenewals(MemoryQueueStore):
    """A store whose renewals never land, as when a worker stalls past its lease."""

    def renew(self, row: QueueRow, *, fence: str, lease_until: float, now: float) -> None:
        """Drop the renewal."""


def test_a_worker_that_lost_its_lease_cannot_store_its_result(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a", pause=0.6)})
    plan = plan_of(root)
    store, io = SilentRenewals(), InMemoryTableIO()
    freeze_plan(plan, store, "run-1")

    def late() -> WorkerSummary:
        time.sleep(0.2)
        return work(plan, store, root, io, worker_id="late", lease_seconds=5.0)

    found = {
        s.worker_id: s
        for s in in_threads(lambda: work(plan, store, root, io, worker_id="stalled", lease_seconds=0.1), late)
    }

    assert found["stalled"].lost == (tid("a"),)
    assert found["late"].ran == (tid("a"),)
    assert store.rows("run-1")[0].owner == "late"


def test_restarted_workers_only_run_the_unfinished_tasks(tmp_path: Path) -> None:
    root = diamond(tmp_path)
    plan = plan_of(root)
    store = MemoryQueueStore()
    rows = freeze_plan(plan, store, "run-1")
    for row in rows[:2]:  # a previous worker finished the first two tasks, then the run stopped
        store.claim(row, now=0.0, owner="before", fence="f", lease_until=1.0)
        done = TaskResult(row.task_id, SUCCEEDED, attempts=1)
        store.finish(row, fence="f", state=SUCCEEDED, result=json.dumps(done.to_dict()), now=0.5)

    assert freeze_plan(plan, store, "run-1")[:2] == store.rows("run-1")[:2]
    work(plan, store, root, InMemoryTableIO({p.physical: 1 for e in plan.entries[:2] for p in e.targets}))

    assert sorted(runs(root)) == sorted(r.task_id.rsplit(".", 1)[1] for r in rows[2:])
    assert {r.state for r in store.rows("run-1")} == {SUCCEEDED}
    assert [r.owner for r in store.rows("run-1")[:2]] == ["before", "before"]


def test_a_worker_refuses_a_run_that_is_not_queued_or_another_plan(tmp_path: Path) -> None:
    root = diamond(tmp_path)
    plan = plan_of(root)
    store = MemoryQueueStore()
    with pytest.raises(PlanError, match="not queued"):
        work(plan, store, root, InMemoryTableIO())
    freeze_plan(plan_of(root, roots=[tid("b")]), store, "run-1")
    with pytest.raises(PlanError, match="another plan"):
        work(plan, store, root, InMemoryTableIO())
    with pytest.raises(ValidationError, match="lease_seconds"):
        work(plan, store, root, InMemoryTableIO(), lease_seconds=0)

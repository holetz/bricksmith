"""A queue task whose claim is lost twice becomes suspect and runs alone, once; lost again, it fails."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.queue import (
    BLOCKED,
    CLAIMED,
    FAILED,
    PENDING,
    SUCCEEDED,
    SUSPECT,
    SUSPECT_LOST,
    MemoryQueueStore,
    QueueRow,
    _Lease,
    freeze_plan,
    settle_lost,
)
from tests.unit.execution.test_task_queue import (
    FakeClock,
    in_threads,
    plan_of,
    runs,
    task_file,
    tid,
    work,
    write_project,
)

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.plan import Plan

LOG = "Path(__file__).parents[3].joinpath('runs.log')"


def logged(name: str, pause: float) -> str:
    """A task that logs its start and its end around a pause."""
    return "\n".join([
        f"class {name.title()}(Task):",
        f"    outputs = '{name}_t'",
        "",
        "    def run(self, ctx):",
        f"        with {LOG}.open('a') as log:",
        f"            log.write('start-{name}\\n')",
        f"        time.sleep({pause})",
        f"        with {LOG}.open('a') as log:",
        f"            log.write('end-{name}\\n')",
        f"        ctx.write('{name}_t', 1)",
        "",
    ])  # fmt: skip


def row_of(store: MemoryQueueStore, name: str) -> QueueRow:
    return next(r for r in store.rows("run-1") if r.task_id == tid(name))


def lose_twice(store: MemoryQueueStore, name: str) -> None:
    """Two workers claim the row and vanish: the second claim takes over the first's expired lease."""
    store.claim(row_of(store, name), now=0.0, owner="gone-1", fence="f1", lease_until=1.0)
    store.claim(row_of(store, name), now=2.0, owner="gone-2", fence="f2", lease_until=3.0)


def queued(root: Path, **durations: float) -> tuple[Plan, MemoryQueueStore]:
    plan = plan_of(root)
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1", durations={tid(k): v for k, v in durations.items()} if durations else None)
    return plan, store


def test_a_claim_lost_twice_is_not_taken_over_but_made_suspect(tmp_path: Path) -> None:
    _, store = queued(write_project(tmp_path, {"a": task_file("a")}))

    lose_twice(store, "a")
    taken = row_of(store, "a")
    assert (taken.state, taken.owner, taken.reclaims, taken.claims) == (CLAIMED, "gone-2", 1, 2)
    assert not taken.claimable(10.0)
    store.claim(taken, now=10.0, owner="third", fence="f3", lease_until=20.0)
    assert row_of(store, "a").owner == "gone-2"

    assert settle_lost(store, store.rows("run-1"), 10.0)

    suspect = row_of(store, "a")
    assert (suspect.state, suspect.suspect, suspect.reclaims, suspect.owner, suspect.token) == (
        SUSPECT, True, 2, "", ""
    )  # fmt: skip


def test_a_first_lost_claim_is_still_taken_over(tmp_path: Path) -> None:
    _, store = queued(write_project(tmp_path, {"a": task_file("a")}))
    store.claim(row_of(store, "a"), now=0.0, owner="gone-1", fence="f1", lease_until=1.0)

    assert not settle_lost(store, store.rows("run-1"), 5.0)
    assert row_of(store, "a").claimable(5.0)


def test_a_suspect_runs_first_and_alone_then_the_rest(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": logged("a", 0.3), "b": logged("b", 0.0), "c": logged("c", 0.0)})
    plan, store = queued(root, a=1.0, b=10.0, c=5.0)
    lose_twice(store, "a")

    summaries = in_threads(
        lambda: work(plan, store, root, InMemoryTableIO(), worker_id="w1"),
        lambda: work(plan, store, root, InMemoryTableIO(), worker_id="w2"),
    )

    assert runs(root)[:2] == ["start-a", "end-a"], "nothing may start while the suspect runs"
    assert sorted(runs(root)[2:]) == ["end-b", "end-c", "start-b", "start-c"]
    done = row_of(store, "a")
    assert (done.state, done.claims) == (SUCCEEDED, 3)
    assert sorted(t for s in summaries for t in s.ran) == [tid("a"), tid("b"), tid("c")]


def test_two_workers_on_one_snapshot_never_claim_two_suspects(tmp_path: Path) -> None:
    _, store = queued(write_project(tmp_path, {"a": task_file("a"), "b": task_file("b")}))
    for name in ("a", "b"):
        lose_twice(store, name)
    settle_lost(store, store.rows("run-1"), 10.0)
    stale = store.rows("run-1")
    assert {r.state for r in stale} == {SUSPECT}

    first = _Lease(store, "A", 30.0, lambda: 11.0).claim(stale)
    second = _Lease(store, "B", 30.0, lambda: 11.0).claim(stale)

    assert first is not None
    assert second is None, "a worker that lost a suspect must not move on to the next suspect"
    assert [(r.task_id, r.state) for r in store.rows("run-1") if r.state == CLAIMED] == [(first[0].task_id, CLAIMED)]


def test_two_workers_of_different_classes_never_claim_two_suspects(tmp_path: Path) -> None:
    _, store = queued(write_project(tmp_path, {"a": task_file("a"), "b": task_file("b")}))
    for name in ("a", "b"):
        lose_twice(store, name)
    settle_lost(store, store.rows("run-1"), 10.0)
    stale = store.rows("run-1")

    first = _Lease(store, "A", 30.0, lambda: 11.0).claim(stale, {tid("a")})
    second = _Lease(store, "B", 30.0, lambda: 11.0).claim(stale, {tid("b")})

    assert first is not None
    assert second is None, "a suspect runs alone: the other class's worker must not claim its own suspect"
    assert [r.task_id for r in store.rows("run-1") if r.state == CLAIMED] == [tid("a")]
    assert row_of(store, "b").state == SUSPECT


def test_a_suspect_waits_for_the_live_claims_to_end(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a"), "b": task_file("b")})
    plan, store = queued(root)
    lose_twice(store, "a")
    store.claim(row_of(store, "b"), now=0.0, owner="busy", fence="fb", lease_until=50.0)
    clock = FakeClock(now=10.0)

    work(plan, store, root, InMemoryTableIO(), clock=clock, wait=clock.wait, poll_seconds=5.0)

    assert clock.now > 50.0, "the suspect must wait until the other claim is no longer live"
    assert runs(root) == ["a", "b"]


def test_a_suspect_lost_again_fails_and_blocks_its_dependents(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a"), "b": task_file("b", "a")})
    plan, store = queued(root)
    lose_twice(store, "a")
    settle_lost(store, store.rows("run-1"), 10.0)
    store.claim(row_of(store, "a"), now=11.0, owner="gone-3", fence="f3", lease_until=12.0)
    assert row_of(store, "a").suspect

    clock = FakeClock(now=20.0)
    work(plan, store, root, InMemoryTableIO(), clock=clock, wait=clock.wait)

    assert runs(root) == []
    failed = row_of(store, "a")
    assert failed.state == FAILED
    assert json.loads(failed.result)["error"]["code"] == SUSPECT_LOST
    assert row_of(store, "b").state == BLOCKED


def test_a_live_claim_is_never_settled(tmp_path: Path) -> None:
    _, store = queued(write_project(tmp_path, {"a": task_file("a")}))
    lose_twice(store, "a")

    assert not settle_lost(store, store.rows("run-1"), 2.5)
    assert row_of(store, "a").state == CLAIMED


def test_a_pending_row_defaults_to_no_reclaims(tmp_path: Path) -> None:
    _, store = queued(write_project(tmp_path, {"a": task_file("a")}))

    row = row_of(store, "a")

    assert (row.state, row.reclaims, row.suspect) == (PENDING, 0, False)

"""The reaper: dead workers' claims go to suspect and their run records close as abandoned; status writes nothing."""

from __future__ import annotations

import json
import os
import socket
from typing import TYPE_CHECKING

from bricksmith.ops.events import RUN_STARTED, TASK_STARTED
from bricksmith.ops.runlog import ABANDONED, RUNNING, read_runs
from bricksmith.runner.queue import (
    CLAIMED,
    FAILED,
    PENDING,
    SUCCEEDED,
    SUSPECT,
    SUSPECT_LOST,
    AttemptBudget,
    MemoryQueueStore,
    QueueRow,
    freeze_plan,
)
from bricksmith.runner.queue_reap import process_alive, queue_status, reap_queue
from tests.unit.execution.test_task_queue import plan_of, task_file, tid, write_project

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.plan import Plan


def unknown(_: str) -> bool | None:
    """Every process is of another host."""
    return None


def opened(tmp_path: Path) -> tuple[Plan, MemoryQueueStore]:
    root = write_project(tmp_path, {"a": task_file("a"), "b": task_file("b")})
    plan = plan_of(root)
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1", now=0.0)
    return plan, store


def row_of(store: MemoryQueueStore, name: str) -> QueueRow:
    return next(r for r in store.rows("run-1") if r.task_id == tid(name))


def log(path: Path, *events: dict[str, object]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        for event in events:
            stream.write(json.dumps({"plan_fingerprint": "fp", "time": "2026-12-07T10:00:00", **event}) + "\n")
    return path


def cancelled_run(tmp_path: Path, owner: str) -> Path:
    """A run record whose worker started task a and was cancelled: no finish ever arrived."""
    return log(
        tmp_path / "runlog" / "events.jsonl",
        {"run_id": "run-1", "kind": TASK_STARTED, "task_id": tid("a"), "fields": {"process": owner}},
    )


def test_a_cancelled_run_record_closes_as_abandoned_and_its_claim_goes_to_suspect(tmp_path: Path) -> None:
    _, store = opened(tmp_path)
    store.claim(row_of(store, "a"), now=1.0, owner="elsewhere-41-0a1b2c3d", fence="f", lease_until=31.0)
    runlog = cancelled_run(tmp_path, "elsewhere-41")

    reap = reap_queue(store, "run-1", now=100.0, alive=unknown, runlog=runlog, apply=True)

    suspect = row_of(store, "a")
    assert (suspect.state, suspect.suspect, suspect.owner) == (SUSPECT, True, "")
    assert [(c.task_id, c.before, c.after) for c in reap.changes] == [(tid("a"), CLAIMED, SUSPECT)]
    assert [c.run_id for c in reap.closed] == ["run-1"]
    assert read_runs(runlog).get("run-1").state == ABANDONED  # type: ignore[union-attr]


def test_a_worker_joining_between_two_claims_leaves_the_run_record_running(tmp_path: Path) -> None:
    plan, store = opened(tmp_path)
    store.claim(row_of(store, "a"), now=1.0, owner="elsewhere-41-0a1b2c3d", fence="f", lease_until=31.0)
    store.finish(row_of(store, "a"), fence="f", state=SUCCEEDED, result="", now=5.0)
    runlog = cancelled_run(tmp_path, "elsewhere-41")

    rows = freeze_plan(plan, store, "run-1", now=11.0, runlog=runlog, alive=unknown)

    assert {r.task_id: r.state for r in rows} == {tid("a"): SUCCEEDED, tid("b"): PENDING}
    assert read_runs(runlog).get("run-1").state == RUNNING  # type: ignore[union-attr]


def test_a_reap_previews_by_default(tmp_path: Path) -> None:
    _, store = opened(tmp_path)
    store.claim(row_of(store, "a"), now=1.0, owner="elsewhere-41-0a1b2c3d", fence="f", lease_until=31.0)
    runlog = cancelled_run(tmp_path, "elsewhere-41")

    reap = reap_queue(store, "run-1", now=100.0, alive=unknown, runlog=runlog)

    assert not reap.applied
    assert [c.after for c in reap.changes] == [SUSPECT]
    assert row_of(store, "a").state == CLAIMED
    assert read_runs(runlog).get("run-1").state == RUNNING  # type: ignore[union-attr]


def test_a_live_claim_keeps_its_row_and_its_run_record(tmp_path: Path) -> None:
    _, store = opened(tmp_path)
    store.claim(row_of(store, "a"), now=1.0, owner="elsewhere-41-0a1b2c3d", fence="f", lease_until=500.0)
    runlog = cancelled_run(tmp_path, "elsewhere-41")

    reap = reap_queue(store, "run-1", now=100.0, alive=unknown, runlog=runlog, apply=True)

    assert (reap.changes, reap.closed) == ((), ())
    assert row_of(store, "a").state == CLAIMED
    assert read_runs(runlog).get("run-1").state == RUNNING  # type: ignore[union-attr]


def test_a_dead_process_on_this_host_is_reaped_before_its_lease_expires(tmp_path: Path) -> None:
    _, store = opened(tmp_path)
    owner = f"{socket.gethostname()}-4242-0a1b2c3d"
    store.claim(row_of(store, "a"), now=1.0, owner=owner, fence="f", lease_until=500.0)

    reap_queue(store, "run-1", now=100.0, alive={owner: False}.get, apply=True)

    assert row_of(store, "a").state == SUSPECT


def test_a_suspect_whose_worker_died_fails(tmp_path: Path) -> None:
    _, store = opened(tmp_path)
    store.mark(row_of(store, "a"), changes={"state": SUSPECT, "suspect": True, "reclaims": 2}, now=2.0)
    store.claim(row_of(store, "a"), now=3.0, owner="gone", fence="f", lease_until=4.0)

    reap_queue(store, "run-1", now=10.0, alive=unknown, apply=True)

    failed = row_of(store, "a")
    assert failed.state == FAILED
    assert json.loads(failed.result)["error"]["code"] == SUSPECT_LOST


def test_adopting_a_queue_reaps_it(tmp_path: Path) -> None:
    plan, store = opened(tmp_path)
    store.claim(row_of(store, "a"), now=1.0, owner="gone", fence="f", lease_until=2.0)
    runlog = cancelled_run(tmp_path, "elsewhere-41")

    rows = freeze_plan(plan, store, "run-1", now=50.0, runlog=runlog, alive=unknown)

    assert {r.task_id: r.state for r in rows} == {tid("a"): SUSPECT, tid("b"): PENDING}
    assert read_runs(runlog).get("run-1").state == ABANDONED  # type: ignore[union-attr]


def test_opening_a_queue_closes_run_records_whose_process_ended(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a")})
    runlog = log(
        tmp_path / "runlog" / "events.jsonl",
        {"run_id": "older", "kind": RUN_STARTED, "fields": {"process": "here-7"}},
        {"run_id": "other", "kind": RUN_STARTED, "fields": {"process": "here-8"}},
    )

    freeze_plan(plan_of(root), MemoryQueueStore(), "run-1", runlog=runlog, alive={"here-7": False}.get)

    runs = read_runs(runlog)
    assert runs.get("older").state == ABANDONED  # type: ignore[union-attr]
    assert runs.get("other").state == RUNNING  # type: ignore[union-attr]


def test_status_writes_nothing_without_reap(tmp_path: Path) -> None:
    _, store = opened(tmp_path)
    store.claim(row_of(store, "a"), now=1.0, owner="gone", fence="f", lease_until=2.0)
    store.claim(row_of(store, "b"), now=1.0, owner="busy", fence="g", lease_until=200.0)
    runlog = cancelled_run(tmp_path, "elsewhere-41")
    rows_before = store.rows("run-1")
    log_before = runlog.read_text(encoding="utf-8")

    status = queue_status(store, "run-1", now=100.0, alive=unknown, runlog=runlog, budget=AttemptBudget(queue=10))

    assert store.rows("run-1") == rows_before
    assert runlog.read_text(encoding="utf-8") == log_before
    assert status.counts == {CLAIMED: 2}
    assert [(c.task_id, c.owner, c.seconds_left) for c in status.claims] == [(tid("b"), "busy", 100.0)]
    assert [c.task_id for c in status.reap.changes] == [tid("a")]
    assert status.attempts == 2
    assert any("would reap" in line for line in status.lines())
    assert status.to_dict()["budget"] == {"task": None, "queue": 10}


def test_status_with_reap_applies_it_and_reports_after(tmp_path: Path) -> None:
    _, store = opened(tmp_path)
    store.claim(row_of(store, "a"), now=1.0, owner="gone", fence="f", lease_until=2.0)

    status = queue_status(store, "run-1", now=100.0, alive=unknown, reap=True)

    assert status.reap.applied
    assert status.counts == {SUSPECT: 1, PENDING: 1}
    assert status.suspects == (tid("a"),)


def test_process_alive_knows_only_this_host() -> None:
    here = socket.gethostname()

    assert process_alive(f"{here}-{os.getpid()}") is True
    assert process_alive(f"{here}-{os.getpid()}-0a1b2c3d") is True
    assert process_alive(f"other-host-{os.getpid()}", host=here) is None
    assert process_alive("not an identity") is None

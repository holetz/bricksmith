"""Every event of a real queue worker reaches its sink, given the sink itself or a RunEvents."""

from __future__ import annotations

import io
import json
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ValidationError
from bricksmith.ops.events import (
    TASK_FINISHED,
    TASK_STARTED,
    WORKER_STARTED,
    EventSink,
    JsonLinesSink,
    ListSink,
    RunEvents,
)
from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.execute import task_worker
from bricksmith.runner.queue import CLAIMED, PENDING, SUCCEEDED, MemoryQueueStore, freeze_plan
from bricksmith.runner.queue_revision import PIN, PinnedRevision, RevisionPolicy
from tests.unit.execution.test_queue_worker_startup import given, queued
from tests.unit.execution.test_task_queue import CTX, diamond, in_threads, plan_of, tid, work

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.plan import Plan

FORMS = ("a sink", "a RunEvents")


def as_form(form: str, sink: EventSink, plan: Plan) -> EventSink | RunEvents:
    """Return what the caller hands the worker as ``events``."""
    return sink if form == "a sink" else RunEvents(sink, plan.fingerprint, run_id="run-1", environment="test")


def read(sink: ListSink | JsonLinesSink, stream: io.StringIO) -> list[dict[str, Any]]:
    """Return the events a sink holds, as the log would carry them."""
    if isinstance(sink, ListSink):
        return [json.loads(e.to_json_line()) for e in sink.events]
    return [json.loads(line) for line in stream.getvalue().splitlines()]


@pytest.mark.parametrize("kind", ["list", "json lines"])
@pytest.mark.parametrize("form", FORMS)
def test_every_event_of_the_run_reaches_the_sink(tmp_path: Path, form: str, kind: str) -> None:
    store, root = queued(tmp_path)
    plan, stream = plan_of(root), io.StringIO()
    sink = ListSink() if kind == "list" else JsonLinesSink(stream)

    summary = work(
        plan, store, root, InMemoryTableIO(), startup=given(), worker_id="w1", worker_class="default",
        events=as_form(form, sink, plan),
    )  # fmt: skip

    events = read(sink, stream)
    assert [(e["kind"], e.get("task_id")) for e in events] == [
        (WORKER_STARTED, None),
        *((kind, task) for task in summary.ran for kind in (TASK_STARTED, TASK_FINISHED)),
    ]
    assert len(summary.ran) == 4
    assert {(e["run_id"], e["plan_fingerprint"], e["environment"]) for e in events} == {
        ("run-1", plan.fingerprint, "test")
    }
    assert (events[0]["fields"]["worker_id"], events[0]["fields"]["worker_class"]) == ("w1", "default")
    assert {e["state"] for e in events if e["kind"] == TASK_FINISHED} == {SUCCEEDED}


@pytest.mark.parametrize("form", FORMS)
def test_two_workers_on_one_queue_log_each_task_once(tmp_path: Path, form: str) -> None:
    root = diamond(tmp_path, pause=0.05)
    plan, store, stream = plan_of(root), MemoryQueueStore(), io.StringIO()
    freeze_plan(plan, store, "run-1")
    sink, tables = JsonLinesSink(stream), InMemoryTableIO()

    def worker(name: str) -> Any:  # noqa: ANN401 - the call in_threads runs
        return lambda: work(
            plan, store, root, tables, startup=given(), worker_id=name, events=as_form(form, sink, plan)
        )

    summaries = in_threads(worker("w1"), worker("w2"))

    events = read(sink, stream)
    for kind in (TASK_STARTED, TASK_FINISHED):
        assert sorted(e["task_id"] for e in events if e["kind"] == kind) == [tid(n) for n in "abcd"]
    claimed = {s.worker_id for s in summaries if s.startup is not None}
    assert sorted(e["fields"]["worker_id"] for e in events if e["kind"] == WORKER_STARTED) == sorted(claimed)
    assert {(e["run_id"], e["plan_fingerprint"]) for e in events} == {("run-1", plan.fingerprint)}


@pytest.mark.parametrize("form", FORMS)
def test_the_task_worker_takes_both_forms(tmp_path: Path, form: str) -> None:
    root = diamond(tmp_path)
    plan, sink = plan_of(root), ListSink()
    run = task_worker(
        plan, project_root=root, execution=CTX, table_io=InMemoryTableIO(), run_id="run-1", revision="test",
        events=as_form(form, sink, plan),
    )  # fmt: skip
    run(plan.entries[0])
    assert [(e.kind, e.run_id) for e in sink.events] == [(TASK_STARTED, "run-1"), (TASK_FINISHED, "run-1")]


@pytest.mark.parametrize(("run_id", "fingerprint"), [("run-2", ""), ("run-1", "another")])
def test_run_events_of_another_run_or_plan_are_refused_before_a_claim(
    tmp_path: Path, run_id: str, fingerprint: str
) -> None:
    store, root = queued(tmp_path)
    plan, sink = plan_of(root), ListSink()
    events = RunEvents(sink, fingerprint or plan.fingerprint, run_id=run_id)

    with pytest.raises(ValidationError) as refused:
        work(plan, store, root, InMemoryTableIO(), startup=given(), events=events)

    has, want = ("another", plan.fingerprint) if fingerprint else ("run-2", "run-1")
    assert f"{has!r} is not this run's {want!r}" in str(refused.value)
    assert {(r.state, r.claims) for r in store.rows("run-1")} == {(PENDING, 0)}
    assert sink.events == []


def test_a_pinned_worker_logs_the_fingerprint_of_the_plan_it_runs(tmp_path: Path) -> None:
    old, new = diamond(tmp_path / "v1"), diamond(tmp_path / "v2")
    (new / "catalogs" / "main" / "flow" / "d.py").unlink()
    store, sink = MemoryQueueStore(), ListSink()
    freeze_plan(plan_of(old), store, "run-1", revision="v1")
    policy = RevisionPolicy(PIN, lambda _: PinnedRevision(plan_of(old), old))
    assert plan_of(new).fingerprint != plan_of(old).fingerprint

    work(plan_of(new), store, new, InMemoryTableIO(), revision="v2", revision_policy=policy, events=sink)

    assert len(sink.events) == 8
    assert {e.plan_fingerprint for e in sink.events} == {plan_of(old).fingerprint}


def test_a_claim_outlives_a_startup_record_that_cannot_be_written(tmp_path: Path) -> None:
    """The first claim is taken before the record is emitted, so an error there would leave the row claimed."""
    store, root = queued(tmp_path)
    plan, stream = plan_of(root), io.StringIO()

    def broken() -> Any:  # noqa: ANN401 - never returns
        msg = "no clock"
        raise RuntimeError(msg)

    events = RunEvents(JsonLinesSink(stream), plan.fingerprint, run_id="run-1", clock=broken)
    summary = work(plan, store, root, InMemoryTableIO(), startup=given(), events=events)

    assert len(summary.ran) == 4
    assert CLAIMED not in {r.state for r in store.rows("run-1")}
    assert events.sink_failures == 9
    assert not stream.getvalue()

"""Run records whose process ended are closed as abandoned; a later start of the run reopens the record."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from bricksmith.context import ExecutionContext
from bricksmith.graph import load_graph
from bricksmith.ops.events import RUN_FINISHED, RUN_STARTED, TASK_STARTED, ListSink
from bricksmith.ops.runlog import ABANDONED, RUNNING, process_identity, read_runs, reap_runs
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.execute import run_plan

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

CTX = ExecutionContext(environment="test", parameters={})
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


def write(path: Path, *events: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        for event in events:
            stream.write(json.dumps({"plan_fingerprint": "fp", "time": "2026-12-07T10:00:00", **event}) + "\n")


def started(run_id: str, process: str, kind: str = RUN_STARTED) -> dict[str, object]:
    event: dict[str, object] = {"run_id": run_id, "kind": kind, "fields": {"process": process}}
    if kind == TASK_STARTED:
        event["task_id"] = "main.flow.a"
    return event


def liveness(known: dict[str, bool]) -> Callable[[str], bool | None]:
    return known.get


def test_a_record_whose_process_ended_is_closed_as_abandoned(tmp_path: Path) -> None:
    store = tmp_path / "events.jsonl"
    write(store, started("r1", "here-10"), started("r1", "here-10", TASK_STARTED), started("r2", "here-11"))

    preview = reap_runs(store, alive=liveness({"here-10": False, "here-11": True}))
    assert [r.run_id for r in preview] == ["r1"]
    assert read_runs(store).get("r1").state == RUNNING  # type: ignore[union-attr]

    reap_runs(store, alive=liveness({"here-10": False, "here-11": True}), apply=True, clock=lambda: NOW)

    runs = read_runs(store)
    closed = runs.get("r1")
    assert closed is not None
    assert (closed.state, closed.finished) == (ABANDONED, "2026-12-07T12:00:00.000+00:00")
    last = json.loads(store.read_text(encoding="utf-8").splitlines()[-1])
    assert (last["kind"], last["state"], last["plan_fingerprint"]) == (RUN_FINISHED, ABANDONED, "fp")
    assert "here-10" in last["fields"]["reaped"]
    assert runs.get("r2").state == RUNNING  # type: ignore[union-attr]


def test_an_unknown_process_is_left_open_unless_its_queue_is_dead(tmp_path: Path) -> None:
    store = tmp_path / "events.jsonl"
    write(store, started("r1", "elsewhere-5"), started("r2", "elsewhere-6"))
    unknown = liveness({})

    assert reap_runs(store, alive=unknown) == []
    reaped = reap_runs(store, alive=unknown, dead_runs={"r1"}, apply=True)

    assert [(r.run_id, r.reason) for r in reaped] == [("r1", "no live claim holds its queue")]
    assert read_runs(store).get("r1").state == ABANDONED  # type: ignore[union-attr]


def test_a_known_live_process_keeps_a_dead_queue_record_open(tmp_path: Path) -> None:
    store = tmp_path / "events.jsonl"
    write(store, started("r1", "here-1"), started("r1", "here-2", TASK_STARTED))

    assert reap_runs(store, alive=liveness({"here-1": False, "here-2": True}), dead_runs={"r1"}) == []


def test_a_finished_or_identityless_record_is_never_reaped(tmp_path: Path) -> None:
    store = tmp_path / "events.jsonl"
    write(
        store,
        started("r1", "here-1"),
        {"run_id": "r1", "kind": RUN_FINISHED, "state": "succeeded"},
        {"run_id": "r2", "kind": RUN_STARTED},
    )

    assert reap_runs(store, alive=liveness({"here-1": False})) == []


def test_a_later_start_returns_an_abandoned_record_to_running(tmp_path: Path) -> None:
    store = tmp_path / "events.jsonl"
    write(store, started("r1", "here-1"))
    reap_runs(store, alive=liveness({"here-1": False}), apply=True)

    write(store, started("r1", "here-2", TASK_STARTED))

    reopened = read_runs(store).get("r1")
    assert reopened is not None
    assert (reopened.state, reopened.finished, reopened.processes) == (RUNNING, "", ["here-1", "here-2"])


def test_a_run_records_its_process_on_its_start_events(tmp_path: Path) -> None:
    folder = tmp_path / "catalogs" / "main" / "flow"
    folder.mkdir(parents=True)
    (folder / "a.py").write_text(
        "from bricksmith.tasks import Task\n\nclass A(Task):\n    def run(self, ctx):\n        pass\n", encoding="utf-8"
    )
    sink = ListSink()

    run_plan(
        build_plan(load_graph(tmp_path)), project_root=tmp_path, execution=CTX, table_io=InMemoryTableIO(),
        events=sink, revision="test",
    )  # fmt: skip

    starts = [e for e in sink.events if e.kind in (RUN_STARTED, TASK_STARTED)]
    assert [e.kind for e in starts] == [RUN_STARTED, TASK_STARTED]
    assert {e.fields["process"] for e in starts} == {process_identity()}
    assert process_identity().rsplit("-", 1)[1].isdigit()

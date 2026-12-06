"""Longest-remaining-path scheduling from past durations, with an optional weight limit, on synthetic plans."""

from __future__ import annotations

import json
import textwrap
import threading
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.context import ExecutionContext
from bricksmith.errors import EXIT_OK, ValidationError
from bricksmith.graph import load_graph
from bricksmith.ops.runlog import DEFAULT_PATH, parse_runs
from bricksmith.plan import PlanEntry, build_plan
from bricksmith.runner import InMemoryTableIO, RunReport, run_plan, service
from bricksmith.runner.loader import load_task_class
from bricksmith.runner.schedule import DEFAULT_SECONDS, durations_from_runs, pick, remaining_paths, weight_of

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from bricksmith.plan import Plan
    from bricksmith.tasks import Task

CTX = ExecutionContext(environment="test", parameters={})
HEADER = "import time\nfrom bricksmith.tasks import Task\n"


def entry(task_id: str, *depends_on: str, ops: Mapping[str, object] | None = None) -> PlanEntry:
    return PlanEntry(task_id, "run", "selected", "root", "task", "x.py", "X", depends_on=depends_on, ops=ops or {})


def write_project(root: Path, files: Mapping[str, str]) -> Path:
    for relative, text in files.items():
        path = root / "catalogs" / "main" / "flow" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(HEADER + textwrap.dedent(text), encoding="utf-8")
    return root


def task_file(name: str, *, reads: str = "", ops: str = "", pause: float = 0.0) -> str:
    lines = [f"class {name.title().replace('_', '')}(Task):", f"    outputs = '{name}_t'"]
    if reads:
        lines.append(f"    reads = '{reads}'")
    if ops:
        lines.append(f"    ops = {ops}")
    lines += ["", "    def run(self, ctx):"]
    if reads:
        lines.append(f"        ctx.read('{reads}')")
    lines += [f"        time.sleep({pause})", f"        ctx.write('{name}_t', 1)", ""]
    return "\n".join(lines)


def plan_of(root: Path) -> Plan:
    return build_plan(load_graph(root, context=CTX))


def tid(name: str) -> str:
    return f"main.flow.{name}"


# --- estimates ---------------------------------------------------------------------------------------------------


def log_lines(*runs: Sequence[tuple[str, str, float]]) -> list[str]:
    lines: list[str] = []
    for number, tasks in enumerate(runs):
        run_id, start = f"r{number}", f"2026-01-{number + 1:02d}T00:00:00"
        lines.append(json.dumps({"run_id": run_id, "kind": "run_started", "time": start}))
        for task_id, state, seconds in tasks:
            event = {"run_id": run_id, "kind": "task_finished", "time": start, "task_id": task_id}
            lines.append(json.dumps({**event, "state": state, "seconds": seconds}))
    return lines


def test_durations_are_the_median_of_successful_runs_only() -> None:
    log = parse_runs(
        log_lines(
            [("a", "succeeded", 2.0), ("b", "succeeded", 7.0)],
            [("a", "succeeded", 4.0), ("b", "failed", 100.0)],
            [("a", "succeeded", 9.0)],
        )
    )
    assert durations_from_runs(log) == {"a": 4.0, "b": 7.0}
    assert durations_from_runs(log, runs=1) == {"a": 9.0}  # most recent run only


def test_remaining_path_sums_the_longest_chain_and_fills_unknown_tasks() -> None:
    entries = [entry("a"), entry("b", "a"), entry("c", "a"), entry("d", "b", "c"), entry("e")]
    paths = remaining_paths(entries, {"a": 1.0, "b": 5.0, "c": 2.0, "d": 3.0})
    assert paths == {"a": 9.0, "b": 8.0, "c": 5.0, "d": 3.0, "e": 2.5}  # e takes the median of the known
    assert remaining_paths([entry("x"), entry("y", "x")], {}) == {"x": 2 * DEFAULT_SECONDS, "y": DEFAULT_SECONDS}


def test_weight_comes_from_ops_and_must_be_a_positive_integer() -> None:
    assert weight_of(entry("a")) == 1
    assert weight_of(entry("a", ops={"weight": 3, "scan_bytes": 10})) == 3
    for bad in (0, -1, 1.5, True, "2"):
        with pytest.raises(ValidationError, match="weight"):
            weight_of(entry("a", ops={"weight": bad}))


def test_pick_honours_priority_concurrency_and_weight() -> None:
    a, b, c = entry("a", ops={"weight": 2}), entry("b", ops={"weight": 2}), entry("c")
    ready = [a, b, c]
    assert pick(ready, running=0, running_weight=0, limit=2) == [a, b]
    assert pick(ready, running=0, running_weight=0, limit=3, priority={"a": 1, "b": 1, "c": 5}) == [c, a, b]
    assert pick(ready, running=0, running_weight=0, limit=3, max_weight=3) == [a, c]  # b does not fit, c backfills
    assert pick(ready, running=1, running_weight=2, limit=3, max_weight=3) == [c]
    heavy = entry("h", ops={"weight": 9})
    assert pick([heavy], running=0, running_weight=0, limit=2, max_weight=3) == [heavy]  # alone
    assert pick([heavy], running=1, running_weight=1, limit=2, max_weight=3) == []


# --- fake-clock makespan -------------------------------------------------------------------------------------------


def simulate(entries: Sequence[PlanEntry], durations: Mapping[str, float], limit: int, *, longest: bool) -> float:
    """Run ``entries`` on a fake clock with the library's selection; return the makespan."""
    order = {e.task_id: i for i, e in enumerate(entries)}
    priority = remaining_paths(entries, durations) if longest else None
    clock, running, done, pending = 0.0, {}, set(), list(entries)
    while pending or running:
        ready = [e for e in pending if all(d in done for d in e.depends_on)]
        for chosen in pick(ready, running=len(running), running_weight=len(running), limit=limit,
                           priority=priority, order=order):  # fmt: skip
            pending.remove(chosen)
            running[chosen.task_id] = clock + durations[chosen.task_id]
        clock = min(running.values())
        for task_id in [t for t, end in running.items() if end == clock]:
            del running[task_id]
            done.add(task_id)
    return clock


def test_longest_path_first_gives_a_shorter_makespan_on_a_fake_clock() -> None:
    entries = [entry("a"), entry("b"), entry("c"), entry("head"), entry("tail", "head")]
    durations = {"a": 1.0, "b": 1.0, "c": 1.0, "head": 1.0, "tail": 5.0}
    in_plan_order = simulate(entries, durations, 2, longest=False)
    longest_first = simulate(entries, durations, 2, longest=True)
    assert (in_plan_order, longest_first) == (7.0, 6.0)


# --- run_plan ------------------------------------------------------------------------------------------------------


def test_run_plan_starts_ready_tasks_by_longest_remaining_path(tmp_path: Path) -> None:
    root = write_project(tmp_path, {
        "a_short.py": task_file("a_short"),
        "b_head.py": task_file("b_head"),
        "c_tail.py": task_file("c_tail", reads="b_head_t"),
    })  # fmt: skip
    plan = plan_of(root)
    by_plan = InMemoryTableIO()
    run_plan(plan, project_root=root, execution=CTX, table_io=by_plan, concurrency=1)
    planned = [e.task_id for e in plan.entries]
    assert [w[0].rsplit(".", 1)[-1] for w in by_plan.writes] == [t.rsplit(".", 1)[-1] + "_t" for t in planned]

    by_path = InMemoryTableIO()
    durations = {tid("a_short"): 1.0, tid("b_head"): 1.0, tid("c_tail"): 10.0}
    report = run_plan(plan, project_root=root, execution=CTX, table_io=by_path, concurrency=1, durations=durations)
    assert report.ok
    assert [w[0].rsplit(".", 1)[-1] for w in by_path.writes] == ["b_head_t", "c_tail_t", "a_short_t"]


class _Meter:
    """Counts the running weight: a task starts when it is loaded and ends when it writes."""

    def __init__(self, weights: Mapping[str, int]) -> None:
        self.weights, self.now, self.peak, self.lock = weights, 0, 0, threading.Lock()

    def loader(self, root: Path, path: str, cls: str) -> type[Task]:
        with self.lock:
            self.now += self.weights[cls]
            self.peak = max(self.peak, self.now)
        return load_task_class(root, path, cls)

    def ended(self, cls: str) -> None:
        with self.lock:
            self.now -= self.weights[cls]


class _MeteredIO(InMemoryTableIO):
    def __init__(self, meter: _Meter, classes: Mapping[str, str]) -> None:
        super().__init__()
        self.meter, self.classes = meter, classes

    def write(
        self, physical: str, data: object, *, operation: str, options: Mapping[str, object] | None = None
    ) -> None:
        super().write(physical, data, operation=operation, options=options)
        self.meter.ended(self.classes[physical.rsplit(".", 1)[-1]])


def test_run_plan_keeps_running_weight_within_the_limit(tmp_path: Path) -> None:
    names = {"h1": 2, "h2": 2, "l1": 1, "l2": 1, "big": 5}
    root = write_project(tmp_path, {
        f"{n}.py": task_file(n, ops=f"{{'weight': {w}}}", pause=0.02) for n, w in names.items()
    })  # fmt: skip
    meter = _Meter({n.title(): w for n, w in names.items()})
    io = _MeteredIO(meter, {f"{n}_t": n.title() for n in names})
    report = run_plan(plan_of(root), project_root=root, execution=CTX, table_io=io, concurrency=4, max_weight=3,
                      loader=meter.loader)  # fmt: skip
    assert report.ok
    assert meter.peak <= 5  # only "big" alone may exceed the limit
    assert len(io.writes) == len(names)


def test_run_plan_without_big_never_exceeds_the_weight_limit(tmp_path: Path) -> None:
    names = {"h1": 2, "h2": 2, "l1": 1, "l2": 1}
    root = write_project(tmp_path, {
        f"{n}.py": task_file(n, ops=f"{{'weight': {w}}}", pause=0.02) for n, w in names.items()
    })  # fmt: skip
    meter = _Meter({n.title(): w for n, w in names.items()})
    io = _MeteredIO(meter, {f"{n}_t": n.title() for n in names})
    report = run_plan(plan_of(root), project_root=root, execution=CTX, table_io=io, concurrency=4, max_weight=3,
                      loader=meter.loader)  # fmt: skip
    assert report.ok
    assert meter.peak <= 3


def test_run_plan_refuses_a_bad_weight_limit_or_weight(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a.py": task_file("a", ops="{'weight': 0}")})
    plan = plan_of(root)
    with pytest.raises(ValidationError, match="max_weight"):
        run_plan(plan, project_root=root, execution=CTX, table_io=InMemoryTableIO(), max_weight=0)
    with pytest.raises(ValidationError, match="weight"):
        run_plan(plan, project_root=root, execution=CTX, table_io=InMemoryTableIO())


# --- CLI -----------------------------------------------------------------------------------------------------------


def test_apply_reads_the_run_log_and_passes_max_weight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_project(tmp_path / "project", {"a.py": task_file("a"), "b.py": task_file("b", reads="a_t")})
    assert service.past_durations(root) is None  # no run log yet
    store = root / DEFAULT_PATH
    store.parent.mkdir(parents=True)
    store.write_text("\n".join(log_lines([(tid("a"), "succeeded", 3.0), (tid("b"), "succeeded", 8.0)])) + "\n")
    assert service.past_durations(root) == {tid("a"): 3.0, tid("b"): 8.0}

    seen: dict[str, object] = {}

    def fake_apply(plan: Plan, _graph: object, **options: object) -> RunReport:
        seen.update(options)
        return RunReport(plan.fingerprint, dry_run=True, concurrency=1, results=())

    monkeypatch.setattr(service, "apply_plan", fake_apply)
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(plan_of(root).to_json(), encoding="utf-8")
    args = ["--json", "run", "apply", "--project", str(root), "--plan", str(plan_file), "--max-weight", "4"]
    assert main(args) == EXIT_OK
    capsys.readouterr()
    assert seen["max_weight"] == 4
    assert seen["durations"] == {tid("a"): 3.0, tid("b"): 8.0}

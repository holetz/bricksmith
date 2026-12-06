"""Run history in the description: export from a run log, and estimates that match the run log's own."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.description import DescribedTask, ProjectDescription, load_description
from bricksmith.description.export import export_description
from bricksmith.errors import EXIT_OK, EXIT_USAGE, ValidationError
from bricksmith.graph import load_graph
from bricksmith.ops.runlog import parse_runs
from bricksmith.runner.schedule import durations_from_description, durations_from_runs, history_from_runs

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

TASKS = """
from bricksmith.tasks import Task

class Source(Task):
    outputs = "source"
    def run(self, ctx): ...

class Sink(Task):
    outputs = "sink"
    reads = "source"
    def run(self, ctx): ...
"""
SOURCE, SINK = "main.demo.source", "main.demo.sink"


def project(root: Path) -> Path:
    path = root / "catalogs/main/demo/flow.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(TASKS), encoding="utf-8")
    (root / "bricksmith.toml").write_text("", encoding="utf-8")
    return root


def log_lines(*runs: Sequence[tuple[str, str, float]]) -> list[str]:
    lines: list[str] = []
    for number, tasks in enumerate(runs):
        run_id, start = f"r{number}", f"2026-01-{number + 1:02d}T00:00:00"
        lines.append(json.dumps({"run_id": run_id, "kind": "run_started", "time": start}))
        for task_id, state, seconds in tasks:
            event = {"run_id": run_id, "kind": "task_finished", "time": start, "task_id": task_id}
            lines.append(json.dumps({**event, "state": state, "seconds": seconds}))
    return lines


RUNS = (
    [(SOURCE, "succeeded", 2.0), (SINK, "succeeded", 7.0)],
    [(SOURCE, "succeeded", 4.0), (SINK, "failed", 100.0)],
    [(SOURCE, "succeeded", 9.0)],
    [("main.demo.gone", "succeeded", 1.0)],
)


def test_history_is_the_successful_samples_newest_first() -> None:
    log = parse_runs(log_lines(*RUNS[:3]))
    assert history_from_runs(log) == {SOURCE: [9.0, 4.0, 2.0], SINK: [7.0]}
    assert history_from_runs(log, runs=1) == {SOURCE: [9.0]}


def test_estimates_from_a_description_match_the_run_log(tmp_path: Path) -> None:
    log = parse_runs(log_lines(*RUNS[:3]))
    graph = load_graph(project(tmp_path))
    description = load_description(export_description(graph, history=history_from_runs(log)).to_json())
    assert durations_from_description(description) == durations_from_runs(log) == {SOURCE: 4.0, SINK: 7.0}
    # ``runs`` counts a task's own history entries here, not the runs of the whole log
    assert durations_from_description(description, runs=1) == {SOURCE: 9.0, SINK: 7.0}


def test_estimates_fall_back_to_the_duration_and_skip_disabled_or_unknown_tasks() -> None:
    description = ProjectDescription(
        tasks=(
            DescribedTask("a", "a", "t", history=(1.0, 3.0), duration_seconds=50.0),
            DescribedTask("b", "b", "t", duration_seconds=6.0),
            DescribedTask("c", "c", "t"),
            DescribedTask("d", "d", "t", enabled=False, history=(9.0,)),
        )
    )
    assert durations_from_description(description) == {"a": 2.0, "b": 6.0}


def test_history_for_an_unknown_task_is_refused(tmp_path: Path) -> None:
    graph = load_graph(project(tmp_path))
    with pytest.raises(ValidationError, match=r"history name unknown task"):
        export_description(graph, history={"main.demo.ghost": [1.0]})


def test_the_cli_exports_history_from_a_run_log(tmp_path: Path) -> None:
    root = project(tmp_path / "p")
    log = tmp_path / "events.jsonl"
    log.write_text("\n".join(log_lines(*RUNS)) + "\n", encoding="utf-8")
    output = tmp_path / "project.json"
    argv = ["project", "export", "--project", str(root), "--output", str(output), "--history", str(log)]
    assert main(argv) == EXIT_OK
    description = load_description(output)
    assert description.task(SOURCE).history == (9.0, 4.0, 2.0)
    assert description.task(SINK).history == (7.0,)
    assert durations_from_description(description) == {SOURCE: 4.0, SINK: 7.0}


def test_the_cli_refuses_a_missing_run_log(tmp_path: Path) -> None:
    root = project(tmp_path / "p")
    assert main(["project", "export", "--project", str(root), "--history", str(tmp_path / "none.jsonl")]) == EXIT_USAGE

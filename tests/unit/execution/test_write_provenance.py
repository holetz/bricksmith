"""The runner hands every table write the task, run, plan and code revision (synthetic project, in-memory I/O)."""

# ruff: noqa: PT018 - dense assertions in synthetic tests

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING, Any

from bricksmith.context import ExecutionContext
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, apply_plan

if TYPE_CHECKING:
    from pathlib import Path

CTX = ExecutionContext(environment="test", parameters={})


class Spy(InMemoryTableIO):
    def __init__(self) -> None:
        super().__init__()
        self.seen: list[dict[str, Any]] = []

    def write(self, physical: str, data: object, *, operation: str, options: Any = None) -> None:  # noqa: ANN401
        self.seen.append(dict(options or {}))
        super().write(physical, data, operation=operation)


def _project(root: Path) -> None:
    path = root / "catalogs/main/sales/raw.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        textwrap.dedent(
            """
            from bricksmith.tasks import Task

            class Raw(Task):
                outputs = "raw_orders"

                def run(self, ctx):
                    ctx.write("raw_orders", [1])
            """
        ),
        encoding="utf-8",
    )
    (root / "bricksmith.toml").write_text("", encoding="utf-8")


def test_every_write_carries_task_run_plan_and_revision(tmp_path: Path) -> None:
    _project(tmp_path)
    graph = load_graph(tmp_path)
    plan = build_plan(graph)
    spy = Spy()
    apply_plan(plan, graph, project_root=tmp_path, execution=CTX, table_io=spy, run_id="run-7", revision="abc123")
    assert spy.seen[0]["provenance"] == {
        "task": "main.sales.raw",
        "run": "run-7",
        "plan": plan.fingerprint,
        "revision": "abc123",
    }


def test_the_revision_defaults_to_the_projects_git_state(tmp_path: Path) -> None:
    _project(tmp_path)
    graph = load_graph(tmp_path)
    spy = Spy()
    apply_plan(build_plan(graph), graph, project_root=tmp_path, execution=CTX, table_io=spy)
    stamp = spy.seen[0]["provenance"]
    assert stamp["revision"] and stamp["run"]

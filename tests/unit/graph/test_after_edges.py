"""``after`` entries become ordering edges: graph order, plan closure, runner blocking and diagnostics."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

from bricksmith.context import ExecutionContext
from bricksmith.graph import load_graph
from bricksmith.graph.model import AFTER
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, run_plan

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.graph import TaskGraph

HEADER = "from bricksmith.tasks import Condition, Task\n"
FLOW = """
class ZFirst(Task):
    def run(self, ctx):
        if ctx.execution.parameters.get("fail"):
            raise RuntimeError("boom")
        ctx.write("z_first", 1)

class ASecond(Task):
    after = "z_first"

    def run(self, ctx):
        ctx.write("a_second", 2)

class Gate(Condition):
    op = "EQUAL_TO"
    left = "1"
    right = "1"
    after = "main.s.a_second"

class Branch(Task):
    after = "gate:true"

    def run(self, ctx):
        ctx.write("branch", 3)
"""


def graph_of(root: Path, flow: str = FLOW) -> TaskGraph:
    path = root / "catalogs/main/s/flow.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(HEADER + textwrap.dedent(flow), encoding="utf-8")
    return load_graph(root)


def test_after_is_an_ordering_edge_honoured_by_the_graph_order(tmp_path: Path) -> None:
    graph = graph_of(tmp_path)
    assert graph.ok, graph.errors
    after = [(e.consumer, e.reference, e.target, e.producer) for e in graph.edges if e.kind == AFTER]
    assert after == [
        ("main.s.a_second", "z_first", None, "main.s.z_first"),
        ("main.s.branch", "gate:true", None, "main.s.gate"),
        ("main.s.gate", "main.s.a_second", None, "main.s.a_second"),
    ]
    assert graph.order() == ("main.s.z_first", "main.s.a_second", "main.s.gate", "main.s.branch")
    assert graph.dependencies("main.s.a_second") == ()
    assert graph.predecessors("main.s.a_second") == ("main.s.z_first",)


def test_the_plan_closes_over_after_targets_and_carries_no_read_for_them(tmp_path: Path) -> None:
    graph = graph_of(tmp_path)
    plan = build_plan(graph, roots=["main.s.a_second"])
    assert [(e.task_id, e.selected_by, e.depends_on, e.reads) for e in plan.entries] == [
        ("main.s.z_first", "upstream", (), ()),
        ("main.s.a_second", "root", ("main.s.z_first",), ()),
    ]
    alone = build_plan(graph, roots=["main.s.a_second"], upstream=False)
    assert [issue.code for issue in alone.errors] == ["missing_upstream"]


def test_a_failed_after_target_blocks_the_task_locally(tmp_path: Path) -> None:
    graph = graph_of(tmp_path)
    plan = build_plan(graph, roots=["main.s.branch"])
    failing = ExecutionContext(environment="test", parameters={"fail": "1"})
    report = run_plan(plan, project_root=tmp_path, execution=failing, table_io=InMemoryTableIO(), concurrency=1)
    assert {r.task_id: r.state for r in report.results} == {
        "main.s.z_first": "failed",
        "main.s.a_second": "blocked",
        "main.s.gate": "skipped",
        "main.s.branch": "succeeded",
    }
    passing = ExecutionContext(environment="test", parameters={})
    report = run_plan(plan, project_root=tmp_path, execution=passing, table_io=InMemoryTableIO(), concurrency=1)
    assert report.ok


def test_unknown_after_names_and_after_cycles_are_graph_errors(tmp_path: Path) -> None:
    unknown = graph_of(tmp_path / "unknown", 'class A(Task):\n    after = ("missing", "other.s.b")\n')
    assert [(d.code, d.subject) for d in unknown.errors] == [
        ("unknown_after", "main.s.a -> missing"),
        ("unknown_after", "main.s.a -> other.s.b"),
    ]
    cyclic = graph_of(
        tmp_path / "cyclic",
        'class A(Task):\n    after = "b"\nclass B(Task):\n    reads = "a"\nclass C(Task):\n    after = "c"\n',
    )
    assert [(d.code, d.subject) for d in cyclic.errors] == [("after_cycle", "main.s.a"), ("after_cycle", "main.s.c")]
    assert "remove an after entry" in cyclic.errors[0].message
    reads = graph_of(
        tmp_path / "reads", 'class A(Task):\n    reads = "b"\n    after = "b"\nclass B(Task):\n    reads = "a"\n'
    )
    assert [d.code for d in reads.errors] == ["cycle"]

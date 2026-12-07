"""An out-of-memory failure is not repeated on the same profile; other errors keep the retry policy."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, RetryPolicy, apply_plan
from bricksmith.runner.retry_class import OUT_OF_MEMORY, is_out_of_memory
from bricksmith.tasks import Task

if TYPE_CHECKING:
    from pathlib import Path

CTX = ExecutionContext(environment="test", parameters={})
SOURCE = """
    from bricksmith.tasks import Task

    class Solo(Task):
        def run(self, ctx):
            pass
"""


def _project(tmp_path: Path) -> Path:
    folder = tmp_path / "catalogs" / "main" / "sales"
    folder.mkdir(parents=True)
    (folder / "solo.py").write_text(textwrap.dedent(SOURCE), encoding="utf-8")
    return tmp_path


def _run(tmp_path: Path, error: Exception, waits: list[float], calls: list[int]) -> object:
    root = _project(tmp_path)
    graph = load_graph(root)
    plan = build_plan(graph)

    def loader(*_: object) -> type[Task]:
        class Body(Task):
            def run(self, ctx: object) -> None:  # noqa: ARG002 - the task API
                calls.append(1)
                raise error

        return Body

    policy = RetryPolicy(max_attempts=3, delay=0.5)
    report = apply_plan(
        plan, graph, project_root=root, execution=CTX, table_io=InMemoryTableIO(), retry=policy,
        sleep=waits.append, loader=loader,
    )  # fmt: skip
    return report.results[0]


@pytest.mark.parametrize(
    "error",
    [
        MemoryError(),
        RuntimeError("java.lang.OutOfMemoryError: Java heap space"),
        RuntimeError("Container killed: exit code 137"),
        RuntimeError("Executor lost: out of memory"),
    ],
)
def test_out_of_memory_fails_at_once_with_a_diagnosis(tmp_path: Path, error: Exception) -> None:
    waits: list[float] = []
    calls: list[int] = []
    result = _run(tmp_path, error, waits, calls)
    assert (result.state, result.reason, result.attempts) == ("failed", "out of memory", 1)  # type: ignore[attr-defined]
    assert result.error["code"] == OUT_OF_MEMORY  # type: ignore[attr-defined]
    assert "not retried on the same profile" in result.error["message"]  # type: ignore[attr-defined]
    assert (len(calls), waits) == (1, [])


def test_other_errors_keep_the_retry_policy(tmp_path: Path) -> None:
    waits: list[float] = []
    calls: list[int] = []
    result = _run(tmp_path, RuntimeError("transient"), waits, calls)
    assert (result.attempts, len(calls), waits) == (3, 3, [0.5, 1.0])  # type: ignore[attr-defined]


def test_the_classifier_follows_the_cause_chain_and_ignores_the_bare_word() -> None:
    inner = MemoryError()
    outer = RuntimeError("task wrapper")
    outer.__cause__ = inner
    assert is_out_of_memory(outer)
    assert not is_out_of_memory(RuntimeError("memory table loaded"))

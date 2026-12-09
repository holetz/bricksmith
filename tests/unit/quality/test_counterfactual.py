"""One task at two Git revisions on identical frozen inputs, gated on its declared key (synthetic repository)."""

from __future__ import annotations

import json
import subprocess
import textwrap
from datetime import date
from typing import TYPE_CHECKING, cast

import pytest

from bricksmith.cli.main import main
from bricksmith.context import ExecutionContext
from bricksmith.errors import EXIT_OK, EXIT_RUN_FAILED, EXIT_VALIDATION
from bricksmith.experiments import InMemoryStore
from bricksmith.quality import RegressionReport, counterfactual
from bricksmith.quality import cli as quality_cli
from bricksmith.quality.counterfactual import MATERIALIZED, PINNED, run_counterfactual
from bricksmith.quality.errors import QualityError
from bricksmith.runner import InMemoryTableIO

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from bricksmith.quality.counterfactual import CounterfactualResult
    from bricksmith.runner.io import TableIO

CTX = ExecutionContext(environment="test", parameters={})
DAY = date(2026, 11, 3)
TASK = "main.sales.totals"
ORDERS = "main.sales.orders"
TOTALS = "main.sales.totals"
ROWS = [{"id": 1, "amount": 10.0}, {"id": 2, "amount": 20.0}, {"id": 3, "amount": 30.0}]

PROJECT = """
    from bricksmith.tasks import SliceTable, Task


    class Rows(list):
        dtypes = [("id", "bigint"), ("day", "date"), ("amount", "double")]


    class Source(Task):
        outputs = "orders"

        def run(self, ctx):
            ctx.write("orders", [])


    class Totals(SliceTable):
        schema = {{"id": "bigint", "day": "date", "amount": "double"}}
        primary_key = ("id", "day")
        period = "day"
        period_column = "day"
        reads = ("orders",)

        def build(self, ctx):
            return Rows({{"id": r["id"], "day": ctx.period.end, "amount": {expression}}} for r in ctx.read("orders"))
"""


def git(root: Path, *argv: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *argv],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def commit(root: Path, expression: str, message: str) -> str:
    path = root / "project/catalogs/main/sales/tables.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(PROJECT.format(expression=expression)), encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def quality_counterfactual_repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    commit(tmp_path, 'r["amount"]', "base")
    commit(tmp_path, 'r["amount"] * (2 if r["id"] == 2 else 1)', "change")
    commit(tmp_path, 'r["amount"]', "revert")
    return tmp_path


def run(  # noqa: PLR0913 - the revisions, the I/O and the optional settings under test
    quality_counterfactual_repo: Path,
    rev_a: str,
    rev_b: str,
    io: TableIO,
    *,
    store: InMemoryStore | None = None,
    keys: Sequence[str] = (),
) -> CounterfactualResult:
    return run_counterfactual(
        quality_counterfactual_repo / "project",
        task=TASK,
        rev_a=rev_a,
        rev_b=rev_b,
        period=DAY,
        context=CTX,
        table_io=io,
        store=store,
        keys=keys,
    )


class LiveIO(InMemoryTableIO):
    """Changes the live input after every read, so only a frozen read stays identical across the runs."""

    def read(self, physical: str) -> object:
        rows = cast("list[dict[str, object]]", super().read(physical))
        self.tables[physical] = [*rows, {"id": 99, "amount": 1.0}]
        return rows


def test_a_changed_column_fails_on_the_declared_key(quality_counterfactual_repo: Path) -> None:
    io = InMemoryTableIO({ORDERS: [dict(r) for r in ROWS]})
    result = run(quality_counterfactual_repo, "HEAD~2", "HEAD~1", io)
    report = result.report
    assert report.verdict == "fail"
    comparison = report.comparisons[TOTALS]
    assert comparison.rows_with_differences == 1
    assert comparison.matched_keys == len(ROWS)
    assert result.exit_code == EXIT_VALIDATION
    a, b = (run.to_dict() for run in result.runs)
    assert a["state"] == b["state"] == "succeeded"
    assert a["commit"] == git(quality_counterfactual_repo, "rev-parse", "HEAD~2")
    assert result.to_dict()["inputs"] == [{"mode": MATERIALIZED, "physical": ORDERS, "version": None}]
    assert io.writes == []


def test_identical_code_passes_and_both_runs_take_the_reference_date(quality_counterfactual_repo: Path) -> None:
    io = InMemoryTableIO({ORDERS: [dict(r) for r in ROWS]})
    result = run(quality_counterfactual_repo, "HEAD~2", "HEAD", io)
    assert result.report.verdict == "pass"
    assert result.exit_code == EXIT_OK
    assert "counterfactual main.sales.totals" in result.to_text()
    assert result.period == DAY.isoformat()


def test_both_runs_read_the_same_frozen_input_while_the_live_table_changes(quality_counterfactual_repo: Path) -> None:
    io = LiveIO({ORDERS: [dict(r) for r in ROWS]})
    result = run(quality_counterfactual_repo, "HEAD~2", "HEAD", io)
    assert io.reads == [ORDERS]
    assert result.report.verdict == "pass"
    assert result.report.comparisons[TOTALS].matched_keys == len(ROWS)


def test_a_versioned_store_pins_the_input(quality_counterfactual_repo: Path) -> None:
    store = InMemoryStore({ORDERS: [dict(r) for r in ROWS]})
    store.put(ORDERS, [dict(r) for r in ROWS[:2]])
    result = run(quality_counterfactual_repo, "HEAD~2", "HEAD~1", store, store=store)
    assert [i.to_dict() for i in result.inputs] == [{"mode": PINNED, "physical": ORDERS, "version": 1}]
    assert store.reads.count(f"{ORDERS}@1") == 2
    assert result.report.comparisons[TOTALS].matched_keys == 2
    assert store.writes == []


def test_an_explicit_key_replaces_the_declared_one(quality_counterfactual_repo: Path) -> None:
    io = InMemoryTableIO({ORDERS: [dict(r) for r in ROWS]})
    result = run(quality_counterfactual_repo, "HEAD~2", "HEAD~1", io, keys=["id"])
    assert result.report.comparisons[TOTALS].plan.keys == ("id",)


def test_a_failed_run_is_a_run_failure(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    commit(tmp_path, 'r["amount"]', "base")
    commit(tmp_path, "1 / 0", "broken")
    io = InMemoryTableIO({ORDERS: [dict(r) for r in ROWS]})
    result = run(tmp_path, "HEAD~1", "HEAD", io)
    assert result.runs[1].to_dict()["state"] == "failed"
    assert result.exit_code == EXIT_RUN_FAILED
    assert any("written only at revision a" in f for f in result.report.failures)


@pytest.mark.parametrize(
    ("task", "rev_a", "message"),
    [
        (TASK, "no-such-rev", "rev-parse"),
        (TASK, "--all", "bad revision"),
        ("main.sales.unknown", "HEAD~2", "cannot run"),
    ],
)
def test_bad_revisions_and_tasks_are_refused(
    quality_counterfactual_repo: Path, task: str, rev_a: str, message: str
) -> None:
    io = InMemoryTableIO({ORDERS: [dict(r) for r in ROWS]})
    with pytest.raises(QualityError, match=message):
        run_counterfactual(
            quality_counterfactual_repo / "project",
            task=task,
            rev_a=rev_a,
            rev_b="HEAD",
            period=DAY,
            context=CTX,
            table_io=io,
        )


def test_an_undeclared_read_is_refused(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    path = tmp_path / "catalogs/main/sales/sneaky.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        textwrap.dedent(
            """
            from bricksmith.tasks import Task


            class Sneaky(Task):
                outputs = "sneaky"
                primary_key = "id"

                def run(self, ctx):
                    ctx.write("sneaky", ctx.io.read("main.sales.secret"))
            """
        ),
        encoding="utf-8",
    )
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "sneaky")
    io = InMemoryTableIO({"main.sales.secret": [{"id": 1}]})
    result = run_counterfactual(
        tmp_path, task="main.sales.sneaky", rev_a="HEAD", rev_b="HEAD", period=DAY, context=CTX, table_io=io
    )
    assert not result.ok
    assert "not a declared input" in str(result.runs[0].report.results[0].error)


def test_a_target_without_a_key_needs_one(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    path = tmp_path / "catalogs/main/sales/plain.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        "from bricksmith.tasks import Task\n\n\nclass Plain(Task):\n    outputs = 'plain'\n\n"
        "    def run(self, ctx):\n        ctx.write('plain', [{'id': 1}])\n",
        encoding="utf-8",
    )
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "plain")
    io = InMemoryTableIO()
    with pytest.raises(QualityError, match="declares no primary_key"):
        run_counterfactual(
            tmp_path, task="main.sales.plain", rev_a="HEAD", rev_b="HEAD", period=DAY, context=CTX, table_io=io
        )
    result = run_counterfactual(
        tmp_path, task="main.sales.plain", rev_a="HEAD", rev_b="HEAD", period=DAY, context=CTX, table_io=io, keys=["id"]
    )
    assert result.report.verdict == "pass"


def test_cli_counterfactual_emits_the_result_and_the_gate_exit_code(
    quality_counterfactual_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    io = InMemoryTableIO({ORDERS: [dict(r) for r in ROWS]})
    monkeypatch.setattr(quality_cli, "_counterfactual_io", lambda _args: (io, None))
    out = tmp_path / "gate.json"
    base = [
        "quality",
        "counterfactual",
        "--project",
        str(quality_counterfactual_repo / "project"),
        "--task",
        TASK,
        "--period",
        "2026-11-03",
    ]
    assert main([*base, "--rev-a", "HEAD~2", "--rev-b", "HEAD", "--json"]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["regression"]["verdict"] == "pass"
    assert payload["runs"]["b"]["revision"] == "HEAD"
    changed = [*base, "--rev-a", "HEAD~2", "--rev-b", "HEAD~1", "--sample-limit", "5", "--report-out", str(out)]
    assert main(changed) == EXIT_VALIDATION
    assert "FAIL main.sales.totals" in capsys.readouterr().out
    report = RegressionReport.from_dict(json.loads(out.read_text(encoding="utf-8")))
    assert report.comparisons[TOTALS].rows_with_differences == 1
    tolerant = [*base, "--rev-a", "HEAD~2", "--rev-b", "HEAD~1", "--tolerance", "amount=abs:20", "--key", "id"]
    assert main(tolerant) == EXIT_OK
    assert io.writes == []


def test_cli_counterfactual_needs_a_valid_period(
    quality_counterfactual_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(quality_cli, "_counterfactual_io", lambda _args: (InMemoryTableIO(), None))
    argv = ["quality", "counterfactual", "--project", str(quality_counterfactual_repo / "project"), "--task", TASK]
    assert main([*argv, "--rev-a", "HEAD", "--rev-b", "HEAD", "--period", "soon"]) == EXIT_VALIDATION


def test_undeclared_row_types_come_from_the_first_non_null_value() -> None:
    rows = [{"id": 1, "amount": None}, {"id": 2, "amount": 2.5}, {"id": 3, "note": None}]
    assert counterfactual._rows_schema(rows, None) == {"id": "bigint", "amount": "double", "note": "string"}  # noqa: SLF001

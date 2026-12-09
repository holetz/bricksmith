"""--period and --today on run plan, run apply and the entrypoint: one reference date or a range run oldest first."""

from __future__ import annotations

import json
import textwrap
from datetime import date
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK, EXIT_USAGE
from bricksmith.params import period_of, shift_period
from bricksmith.runner import InMemoryTableIO, run_entrypoint

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

PROJECT = """
    from bricksmith.tasks import SliceTable, Task


    class Frame:
        dtypes = [("id", "bigint"), ("closing", "date")]


    class MonthlySales(SliceTable):
        schema = {"id": "bigint", "closing": "date"}
        partition_by = "closing"
        period = "month_end"

        def build(self, ctx):
            return Frame()


    class Lookup(Task):
        outputs = "lookup"
        operations = ("overwrite",)

        def run(self, ctx):
            ctx.write("lookup", ctx.period)
"""
MONTHLY = "main.sales.monthly_sales"


class RecordingIO(InMemoryTableIO):
    def __init__(self) -> None:
        super().__init__()
        self.slices: list[object] = []

    def write(
        self, physical: str, data: object, *, operation: str, options: Mapping[str, object] | None = None
    ) -> None:
        super().write(physical, data, operation=operation, options=options)
        if options and "partitions" in options:
            self.slices.append(options["partitions"])


@pytest.fixture
def period_cli_root(tmp_path: Path) -> Path:
    path = tmp_path / "catalogs/main/sales/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    return tmp_path


def entrypoint(period_cli_root: Path, *extra: str, io: InMemoryTableIO | None = None) -> int:
    return run_entrypoint(["--project", str(period_cli_root), *extra], table_io=io or RecordingIO())


def test_entrypoint_period_is_normalised_and_shown_in_the_report(
    period_cli_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    io = RecordingIO()
    assert entrypoint(period_cli_root, "--period", "2026-11-15", "--json", io=io) == EXIT_OK
    report = json.loads(capsys.readouterr().out)
    periods = {r["task_id"]: r.get("period") for r in report["results"]}
    assert periods == {MONTHLY: "2026-11-30", "main.sales.lookup": None}
    assert io.slices == [[{"closing": "2026-11-30"}]]


def test_entrypoint_without_a_period_takes_the_last_completed_period(period_cli_root: Path) -> None:
    io = RecordingIO()
    assert entrypoint(period_cli_root, "--period", "", io=io) == EXIT_OK
    expected = shift_period(period_of(date.today(), "month_end"), 1).key  # noqa: DTZ011 - the runner's own default
    assert io.slices == [[{"closing": expected}]]


def test_entrypoint_today_is_the_reference_without_a_period(period_cli_root: Path) -> None:
    io = RecordingIO()
    assert entrypoint(period_cli_root, "--today", "2026-11-15", "--period", "", io=io) == EXIT_OK
    assert entrypoint(period_cli_root, "--today", "2026-11-15", "--period", "2026-03-02", io=io) == EXIT_OK
    assert io.slices == [[{"closing": "2026-10-31"}], [{"closing": "2026-03-31"}]]


def test_a_range_runs_every_period_oldest_first(period_cli_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    io = RecordingIO()
    assert entrypoint(period_cli_root, "--period", "2026-08-15..2026-10-31", io=io) == EXIT_OK
    assert io.slices == [[{"closing": "2026-08-31"}], [{"closing": "2026-09-30"}], [{"closing": "2026-10-31"}]]
    out = capsys.readouterr().out
    assert out.index("period 2026-08-31") < out.index("period 2026-09-30") < out.index("period 2026-10-31")


def test_dry_run_lists_the_resolved_period(period_cli_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    io = RecordingIO()
    assert entrypoint(period_cli_root, "--period", "2026-03-02", "--dry-run", io=io) == EXIT_OK
    assert f"not-run    {MONTHLY}  dry run  period 2026-03-31" in capsys.readouterr().out
    assert io.writes == []


def test_run_plan_shows_each_period_of_a_range(period_cli_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", "plan", "--project", str(period_cli_root), "--period", "2026-01-01..2026-02-28"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "period 2026-01-31\n" in out
    assert f"run   {MONTHLY}  [root] selected  period 2026-02-28" in out
    assert (
        main(["run", "plan", "--project", str(period_cli_root), "--period", "2026-01-01..2026-02-28", "--json"])
        == EXIT_OK
    )
    plans = json.loads(capsys.readouterr().out)
    assert [p["selection"]["period"] for p in plans] == ["2026-01-31", "2026-02-28"]
    assert all(p["selection"]["period_exact"] for p in plans)


def test_run_plan_json_carries_the_period_of_a_date(period_cli_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", "plan", "--project", str(period_cli_root), "--period", "2027-02-10", "--json"]) == EXIT_OK
    entries = {e["task_id"]: e for e in json.loads(capsys.readouterr().out)["entries"]}
    assert "period" not in entries["main.sales.lookup"]
    assert entries[MONTHLY]["period"] == {"end": "2027-02-28", "start": "2027-02-01", "type": "month_end"}


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (("--period", "2026-02-30"), "is not an ISO date"),
        (("--period", "2026-03-01..2026-01-01"), "after end"),
        (("--period", "2026-01-01..2026-01-30"), "no period"),
        (("--period", "2026-01-01..2026-03-31", "--report", "r.json"), "--report keeps one run"),
        (("--period", "2026-01-01", "--plan", "p.json"), "already carries its period"),
        (("--today", "2026-01-01", "--plan", "p.json"), "already carries its period"),
        (
            (
                "--today",
                "2026-13-01",
            ),
            "--today '2026-13-01' is not an ISO date",
        ),
    ],
)
def test_invalid_period_options(
    period_cli_root: Path, capsys: pytest.CaptureFixture[str], extra: tuple[str, ...], message: str
) -> None:
    assert entrypoint(period_cli_root, *extra) != EXIT_OK
    assert message in capsys.readouterr().err


def test_run_plan_refuses_to_save_a_range(period_cli_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = str(period_cli_root / "plan.json")
    code = main(["run", "plan", "--project", str(period_cli_root), "--period", "2026-01-01..2026-03-31", "--out", out])
    assert code == EXIT_USAGE
    assert "--out keeps one plan" in capsys.readouterr().err

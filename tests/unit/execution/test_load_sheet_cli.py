"""``run plan --sheet`` prints and saves the load sheet; ``run apply --sheet`` runs it under its ceiling."""

# ruff: noqa: PT018 - dense assertions in synthetic tests

from __future__ import annotations

import json
import textwrap
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK, EXIT_USAGE, EXIT_VALIDATION, UsageError
from bricksmith.runner import InMemoryTableIO, service
from bricksmith.storage.provenance import WriteEvent, WriteProvenance

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

PROJECT = """
    from bricksmith.tasks import SliceTable


    class Frame:
        dtypes = [("id", "bigint"), ("closing", "date")]


    class MonthlySales(SliceTable):
        schema = {"id": "bigint", "closing": "date"}
        partition_by = "closing"
        period = "month_end"

        def build(self, ctx):
            return Frame()
"""
TASK = "main.sales.monthly_sales"
RANGE = "2026-01-01..2026-03-31"


class RowsIO(InMemoryTableIO):
    def __init__(self) -> None:
        super().__init__()
        self.periods: list[object] = []

    def has_rows(self, physical: str, column: str, key: str) -> bool:  # noqa: ARG002 - the protocol's signature
        return True

    def write(
        self, physical: str, data: object, *, operation: str, options: Mapping[str, object] | None = None
    ) -> None:
        super().write(physical, data, operation=operation, options=options)
        self.periods.append(dict(options or {}).get("provenance", {}).get("period"))  # type: ignore[union-attr]


class History:
    def __init__(self, periods: Sequence[str]) -> None:
        at = datetime(2026, 4, 2, tzinfo=UTC)
        self.events = [
            WriteEvent(at, "WRITE", data=True, provenance=WriteProvenance(TASK, "r1", "fp", "abc", p)) for p in periods
        ]

    def history(self, physical: str) -> Sequence[WriteEvent]:  # noqa: ARG002 - the protocol's signature
        return self.events


@pytest.fixture
def load_sheet_cli_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, RowsIO]:
    path = tmp_path / "catalogs/main/sales/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    io = RowsIO()
    monkeypatch.setattr(service, "default_table_io", lambda *_args, **_kwargs: io)
    monkeypatch.setattr("bricksmith.runner.load.git_code_check", lambda _root: lambda _rev, _path: False)
    return tmp_path, io


def fresh(monkeypatch: pytest.MonkeyPatch, *periods: str) -> None:
    monkeypatch.setattr(service, "history_factory", lambda _io: History(periods))


def test_run_plan_sheet_prints_the_verdict_and_saves_the_sheet(
    load_sheet_cli_project: tuple[Path, RowsIO], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root, _ = load_sheet_cli_project
    fresh(monkeypatch, "2026-01-31", "2026-02-28")
    out = root / "sheet.json"
    args = ["run", "plan", "--project", str(root), "--period", RANGE, "--sheet", "--budget", "600"]
    assert main([*args, "--out", str(out)]) == EXIT_OK
    text = capsys.readouterr().out
    assert "asked 3  fresh 2  build 1" in text and "verdict  run" in text and "ceiling 600 s" in text
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert (saved["verdict"], saved["timeout_seconds"], len(saved["plans"])) == ("run", 600, 3)
    assert main([*args, "--json"]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert [p["state"] for p in payload["tasks"][0]["periods"]] == ["fresh", "fresh", "build"]


def test_run_apply_sheet_builds_only_the_stale_periods_under_the_ceiling(
    load_sheet_cli_project: tuple[Path, RowsIO], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, io = load_sheet_cli_project
    fresh(monkeypatch, "2026-01-31", "2026-02-28")
    out = root / "sheet.json"
    plan = ["run", "plan", "--project", str(root), "--period", RANGE, "--sheet", "--budget", "600", "--out", str(out)]
    assert main(plan) == EXIT_OK
    seen: list[object] = []
    original = service.apply_plan

    def spy(*args: object, **kwargs: object) -> object:
        seen.append(kwargs.get("ceiling"))
        return original(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(service, "apply_plan", spy)
    code = main(["run", "apply", "--project", str(root), "--sheet", str(out), "--no-input-check"])
    assert code == EXIT_OK
    assert io.periods == ["2026-03-31"]
    assert len(seen) == 3 and all(isinstance(c, float) and 0 < c <= 600 for c in seen)


def test_run_apply_refuses_a_sheet_whose_verdict_is_not_run(
    load_sheet_cli_project: tuple[Path, RowsIO], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root, io = load_sheet_cli_project
    fresh(monkeypatch, "2026-01-31", "2026-02-28", "2026-03-31")
    out = root / "sheet.json"
    assert main(["run", "plan", "--project", str(root), "--period", RANGE, "--sheet", "--out", str(out)]) == EXIT_OK
    assert main(["run", "apply", "--project", str(root), "--sheet", str(out)]) == EXIT_VALIDATION
    assert "do-not-run: every asked period is fresh" in capsys.readouterr().err and io.periods == []


def test_the_sheet_options_refuse_what_they_cannot_combine_with(
    load_sheet_cli_project: tuple[Path, RowsIO], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = load_sheet_cli_project
    fresh(monkeypatch)
    base = ["--project", str(root), "--period", RANGE]
    assert main(["run", "plan", *base, "--budget", "60"]) == EXIT_USAGE
    assert main(["run", "plan", *base, "--sheet", "--skip-present"]) == EXIT_USAGE
    out = root / "sheet.json"
    assert main(["run", "plan", *base, "--sheet", "--out", str(out)]) == EXIT_OK
    assert main(["run", "apply", *base, "--sheet", str(out)]) == EXIT_USAGE
    (root / "bad.json").write_text("{}", encoding="utf-8")
    assert main(["run", "apply", "--project", str(root), "--sheet", str(root / "bad.json")]) == EXIT_USAGE


def test_the_spark_history_needs_a_spark_backend() -> None:
    with pytest.raises(UsageError, match="Spark backend"):
        service.history_factory(InMemoryTableIO())

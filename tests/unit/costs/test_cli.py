"""The ``costs`` group: report and check from a row file and through a fake SQL runner, exits and JSON."""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.costs import cli as costs_cli

if TYPE_CHECKING:
    from pathlib import Path

GOOD = [
    {"usage_date": "2026-12-05", "attribution": "job:a", "resource_kind": "job", "quantity": 95.0, "list_cost": 95.0},
    {
        "usage_date": "2026-12-05",
        "attribution": "unattributed",
        "resource_kind": "none",
        "quantity": 5.0,
        "list_cost": 5.0,
    },
]
BAD = [{**GOOD[0], "list_cost": 85.0}, {**GOOD[1], "list_cost": 15.0}]
for _row in (*GOOD, *BAD):
    _row.update(usage_unit="DBU", currency="USD", priced=True, sku_name="JOBS")
WASTED = [{"usage_date": "2026-12-05", "list_cost": 2.0, "currency": "USD"}]


class FakeRunner:
    """Answers the table read by the table's name and keeps every call."""

    def __init__(self, tables: dict[str, list[dict[str, Any]]]) -> None:
        self.tables = tables
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def run(self, statement: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        self.calls.append((statement, dict(params)))
        return self.tables[statement.split(" FROM ")[1].split(" WHERE ", maxsplit=1)[0]]


def write(path: Path, rows: list[dict[str, Any]]) -> str:
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    return str(path)


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = main(list(args))
    out = capsys.readouterr()
    return code, out.out, out.err


def test_check_passes_with_exit_0_and_fails_with_exit_4(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    good = write(tmp_path / "good.jsonl", GOOD)
    code, out, _ = run(capsys, "costs", "check", "--project", str(tmp_path), "--rows", good, "--as-of", "2026-12-10")
    assert code == 0
    assert "FO001 ok" in out
    bad = write(tmp_path / "bad.jsonl", BAD)
    code, out, _ = run(
        capsys, "costs", "check", "--project", str(tmp_path), "--rows", bad, "--as-of", "2026-12-10", "--json"
    )
    data = json.loads(out)
    assert code == 4
    assert data["failed"] is True
    assert data["rules"][0]["findings"][0]["subject"] == "unattributed"
    assert out == json.dumps(data, indent=2, sort_keys=True) + "\n"


def test_check_reads_wasted_rows_from_a_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rows, wasted = write(tmp_path / "r.jsonl", GOOD), write(tmp_path / "w.jsonl", WASTED)
    args = ("costs", "check", "--project", str(tmp_path), "--rows", rows, "--as-of", "2026-12-10", "--json")
    code, out, _ = run(capsys, *args, "--wasted-rows", wasted)
    assert code == 0
    assert next(r for r in json.loads(out)["rules"] if r["code"] == "FO003")["state"] == "ok"  # 2 of 95 is 2.1%


def test_the_table_and_the_file_give_the_same_findings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = FakeRunner({"a.b.costs": BAD, "a.b.wasted": WASTED})
    monkeypatch.setattr(costs_cli, "runner_factory", lambda _args: runner)
    common = ("--project", str(tmp_path), "--as-of", "2026-12-10", "--json")
    from_file = run(
        capsys, "costs", "check", *common, "--rows", write(tmp_path / "b.jsonl", BAD), "--wasted-rows",
        write(tmp_path / "w.jsonl", WASTED),
    )  # fmt: skip
    from_table = run(
        capsys, "costs", "check", *common, "--table", "a.b.costs", "--wasted-table", "a.b.wasted", "--warehouse", "w1"
    )
    assert from_file[0] == from_table[0] == 4
    assert json.loads(from_file[1]) == json.loads(from_table[1])
    statement, params = runner.calls[0]
    assert statement == "SELECT * FROM a.b.costs WHERE usage_date >= CAST(:since AS DATE)"
    since = date(2026, 12, 10) - timedelta(days=costs_cli.history_days(costs_cli._config_for(tmp_path)))  # noqa: SLF001
    assert params == {"since": since.isoformat()}


def test_the_table_default_comes_from_the_project_configuration(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "bricksmith.toml").write_text('[costs]\ntable = "c.s.usage"\n', encoding="utf-8")
    runner = FakeRunner({"c.s.usage": GOOD})
    monkeypatch.setattr(costs_cli, "runner_factory", lambda _args: runner)
    code, _, _ = run(capsys, "costs", "check", "--project", str(tmp_path), "--warehouse", "w", "--as-of", "2026-12-10")
    assert code == 0
    assert "c.s.usage" in runner.calls[0][0]


@pytest.mark.parametrize(
    "extra",
    [
        ("--table", "a.b.c"),  # no warehouse
        ("--table", "a b", "--warehouse", "w"),  # not a table name
        (),  # no source at all
        ("--rows", "x.jsonl", "--table", "a.b.c"),  # both sources
    ],
)
def test_a_source_that_is_missing_or_ambiguous_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], extra: tuple[str, ...]
) -> None:
    code, _, err = run(capsys, "costs", "check", "--project", str(tmp_path), *extra)
    assert code == 2
    assert "usage_error" in err


def test_report_prints_the_table_json_and_writes_the_html(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rows = write(tmp_path / "r.jsonl", GOOD)
    base = ("costs", "report", "--project", str(tmp_path), "--rows", rows, "--as-of", "2026-12-10")
    code, out, _ = run(capsys, *base, "--window", "30d")
    assert code == 0
    assert "job:a" in out
    assert "total" in out
    html = tmp_path / "out.html"
    code, out, _ = run(capsys, *base, "--by", "day", "--json", "--html", str(html))
    data = json.loads(out)
    assert code == 0
    assert data["by"] == "day"
    assert data["html"] == str(html)
    assert "<svg" in html.read_text(encoding="utf-8")


def test_report_refuses_a_bad_window_and_a_bad_grouping(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rows = write(tmp_path / "r.jsonl", GOOD)
    base = ("costs", "report", "--project", str(tmp_path), "--rows", rows)
    assert run(capsys, *base, "--window", "soon")[0] == 2
    assert run(capsys, *base, "--by", "team")[0] == 2

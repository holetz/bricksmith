"""The shared, table-backed partial-period ledger: the store, its setting and the run commands that use it."""

from __future__ import annotations

import json
import textwrap
from datetime import date
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import ConfigError
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, apply_plan
from bricksmith.runner.partial import (
    PartialLedger,
    PartialPeriod,
    TablePartialLedger,
    ledger_setting,
    record_partial_periods,
)

if TYPE_CHECKING:
    from pathlib import Path

LEDGER = "ops.state.partial_periods"
TASK = "main.web.daily_visits"
APRIL = "2026-04-30"


class Rows:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def collect(self) -> list[dict[str, Any]]:
        return self.rows


class Catalog:
    def __init__(self, spark: TableSpark) -> None:
        self.owner = spark

    def tableExists(self, name: str) -> bool:  # noqa: N802 - Spark API name
        return name in self.owner.created


class TableSpark:
    """A Spark stand-in that keeps the ledger rows and records every statement."""

    def __init__(self) -> None:
        self.statements: list[str] = []
        self.created: set[str] = set()
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}
        self.catalog = Catalog(self)
        self.pending: list[PartialPeriod] = []
        self.dropped: list[str] = []

    def sql(self, statement: str) -> Rows:
        self.statements.append(statement)
        if statement.startswith("CREATE TABLE IF NOT EXISTS"):
            self.created.add(statement.split()[5].replace("`", ""))
        elif statement.startswith("MERGE INTO"):
            for entry in self.pending:
                row = entry.to_dict()
                row["segments"] = json.dumps(row["segments"], sort_keys=True)
                self.rows[(entry.task_id, entry.period)] = row
            self.pending = []
        elif statement.startswith("DELETE FROM"):
            for key in self.dropped:
                task, _, period = key.rpartition("@")
                self.rows.pop((task, period), None)
            self.dropped = []
        elif statement.startswith("SELECT"):
            return Rows(list(self.rows.values()))
        return Rows([])


class RecordingLedger(TablePartialLedger):
    """Feeds the fake session what each statement means, so reads return what was saved."""

    def save(self, changed: Any, removed: Any) -> None:  # noqa: ANN401 - mirrors the store signature
        spark: TableSpark = self.spark
        spark.pending = list(changed.values())
        spark.dropped = list(removed)
        super().save(changed, removed)


def entry(values: tuple[str, ...]) -> PartialPeriod:
    return PartialPeriod(TASK, APRIL, TASK, (("region", values),))


def test_reading_a_missing_table_is_empty_and_creates_nothing() -> None:
    spark = TableSpark()
    assert TablePartialLedger(LEDGER, spark).read() == {}
    assert spark.statements == []


def test_saving_creates_the_table_once_and_upserts_by_key() -> None:
    spark = TableSpark()
    ledger = TablePartialLedger(LEDGER, spark)
    ledger.save({entry(("north",)).key: entry(("north",))}, [])
    create, merge = spark.statements
    assert create == (
        "CREATE TABLE IF NOT EXISTS `ops`.`state`.`partial_periods` "
        "(`task_id` STRING, `period` STRING, `physical` STRING, `segments` STRING) USING DELTA"
    )
    assert merge.startswith("MERGE INTO `ops`.`state`.`partial_periods` AS t USING (SELECT 'main.web.daily_visits'")
    assert '\'{"region": ["north"]}\' AS `segments`' in merge
    assert "ON t.`task_id` = s.`task_id` AND t.`period` = s.`period`" in merge
    assert "WHEN MATCHED THEN UPDATE SET" in merge
    assert "WHEN NOT MATCHED THEN INSERT" in merge


def test_saving_deletes_removed_keys_and_quotes_values() -> None:
    spark = TableSpark()
    TablePartialLedger(LEDGER, spark).save({}, ["main.web.o'neil@2026-04-30"])
    assert spark.statements[-1] == (
        "DELETE FROM `ops`.`state`.`partial_periods` "
        "WHERE (`task_id` = 'main.web.o\\'neil' AND `period` = '2026-04-30')"
    )


def test_saving_nothing_runs_no_statement() -> None:
    spark = TableSpark()
    TablePartialLedger(LEDGER, spark).save({}, [])
    assert spark.statements == []


def test_the_table_reads_back_what_was_saved() -> None:
    spark = TableSpark()
    ledger = RecordingLedger(LEDGER, spark)
    ledger.save({entry(("north", "south")).key: entry(("north", "south"))}, [])
    assert ledger.read() == {f"{TASK}@{APRIL}": entry(("north", "south"))}
    assert [p.key for p in ledger.periods()] == [f"{TASK}@{APRIL}"]
    assert ledger.source == LEDGER


def test_an_unreadable_row_is_a_config_error() -> None:
    spark = TableSpark()
    spark.created.add(LEDGER)
    spark.rows[(TASK, APRIL)] = {"task_id": TASK, "period": APRIL, "physical": TASK, "segments": "not json"}
    with pytest.raises(ConfigError, match="unreadable row"):
        TablePartialLedger(LEDGER, spark).read()


def test_a_session_factory_connects_on_first_use() -> None:
    calls: list[int] = []

    def factory() -> TableSpark:
        calls.append(1)
        return TableSpark()

    ledger = TablePartialLedger(LEDGER, factory)
    assert calls == []
    ledger.read()
    ledger.read()
    assert calls == [1]


PROJECT = """
    from bricksmith.tasks import SliceTable


    class Rows(list):
        dtypes = [("day", "date"), ("region", "string"), ("visits", "bigint")]


    class DailyVisits(SliceTable):
        schema = {"day": "date", "region": "string", "visits": "bigint"}
        partition_by = "day"
        period = "month_end"

        def build(self, ctx):
            return Rows()
"""
CTX = ExecutionContext(environment="test", parameters={})


def write_project(root: Path, toml: str = "") -> Path:
    path = root / "catalogs/main/web/tables.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    if toml:
        (root / "bricksmith.toml").write_text(toml, encoding="utf-8")
    return root


def _run(root: Path, ledger: TablePartialLedger, segments: dict[str, tuple[str, ...]] | None = None) -> None:
    graph = load_graph(root)
    plan = build_plan(graph, roots=[TASK], period=date(2026, 4, 15), segments=segments)
    report = apply_plan(plan, graph, project_root=root, execution=CTX, table_io=InMemoryTableIO())
    assert report.ok
    record_partial_periods(plan, report, ledger)


def test_record_partial_periods_saves_only_the_keys_that_change(tmp_path: Path) -> None:
    root = write_project(tmp_path)
    spark = TableSpark()
    ledger = RecordingLedger(LEDGER, spark)
    _run(root, ledger, {"region": ("north",)})
    _run(root, ledger, {"region": ("south",)})
    assert ledger.read() == {f"{TASK}@{APRIL}": entry(("north", "south"))}
    before = len(spark.statements)
    _run(root, ledger, {"region": ("south",)})
    assert [s.split()[0] for s in spark.statements[before:]] == ["SELECT"]
    _run(root, ledger)
    assert ledger.read() == {}
    assert spark.statements[-2].startswith("DELETE FROM")


def test_the_json_ledger_saves_key_by_key(tmp_path: Path) -> None:
    ledger = PartialLedger(tmp_path / "partial.json")
    other = PartialPeriod("main.web.other", APRIL, "main.web.other", (("region", ("east",)),))
    ledger.write({other.key: other})
    ledger.save({entry(("north",)).key: entry(("north",))}, [])
    assert set(ledger.read()) == {other.key, entry(("north",)).key}
    ledger.save({}, [other.key])
    assert set(ledger.read()) == {entry(("north",)).key}
    assert ledger.source == str(tmp_path / "partial.json")


@pytest.mark.parametrize(
    ("toml", "expected"),
    [
        ("", None),
        ("[periods]\n", None),
        (f'[periods]\npartial_ledger = "{LEDGER}"\n', LEDGER),
    ],
)
def test_ledger_setting_reads_the_periods_table(tmp_path: Path, toml: str, expected: str | None) -> None:
    (tmp_path / "bricksmith.toml").write_text(toml, encoding="utf-8")
    assert ledger_setting(tmp_path) == expected


def test_ledger_setting_without_a_project_file_is_none(tmp_path: Path) -> None:
    assert ledger_setting(tmp_path) is None


@pytest.mark.parametrize(
    "toml",
    ['[periods]\npartial_ledger = "state.partial"\n', "[periods]\npartial_ledger = 3\n", 'periods = "x"\n'],
)
def test_ledger_setting_refuses_a_bad_value(tmp_path: Path, toml: str) -> None:
    (tmp_path / "bricksmith.toml").write_text(toml, encoding="utf-8")
    with pytest.raises(ConfigError, match=r"\[periods\]"):
        ledger_setting(tmp_path)

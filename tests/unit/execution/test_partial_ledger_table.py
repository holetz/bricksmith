"""The shared, table-backed partial-period ledger: the store, its setting and the run commands that use it."""

from __future__ import annotations

import json
import re
import textwrap
from datetime import date
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.context import ExecutionContext
from bricksmith.errors import EXIT_OK, ConfigError
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, apply_plan, run_entrypoint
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
    def __init__(self, partial_ledger_table_spark: TableSpark) -> None:
        self.owner = partial_ledger_table_spark

    def tableExists(self, name: str) -> bool:  # noqa: N802 - Spark API name
        return name in self.owner.created


LITERAL = r"'((?:[^'\\]|\\.)*)'"


def unquote(text: str) -> str:
    return re.sub(r"\\(.)", r"\1", text)


class TableSpark:
    """A Spark stand-in that applies the ledger's statements to rows and records every statement."""

    def __init__(self) -> None:
        self.statements: list[str] = []
        self.created: set[str] = set()
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}
        self.catalog = Catalog(self)

    def sql(self, statement: str) -> Rows:
        self.statements.append(statement)
        if statement.startswith("CREATE TABLE IF NOT EXISTS"):
            self.created.add(statement.split()[5].replace("`", ""))
        elif statement.startswith("MERGE INTO"):
            values = [unquote(v) for v, _ in re.findall(LITERAL + r" AS `(\w+)`", statement)]
            for i in range(0, len(values), 4):
                row: dict[str, Any] = dict(
                    zip(("task_id", "period", "physical", "segments"), values[i : i + 4], strict=True)
                )
                self.rows[(row["task_id"], row["period"])] = row
        elif statement.startswith("DELETE FROM"):
            for task, period in re.findall(rf"`task_id` = {LITERAL} AND `period` = {LITERAL}", statement):
                self.rows.pop((unquote(task), unquote(period)), None)
        elif statement.startswith("SELECT"):
            return Rows(list(self.rows.values()))
        return Rows([])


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
    ledger = TablePartialLedger(LEDGER, spark)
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
    ledger = TablePartialLedger(LEDGER, spark)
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


SHARED = f'[periods]\npartial_ledger = "{LEDGER}"\n'
ONLY = ["--task", TASK, "--no-upstream", "--period", "2026-04-15"]


@pytest.fixture
def partial_ledger_table_spark(monkeypatch: pytest.MonkeyPatch) -> TableSpark:
    session = TableSpark()
    monkeypatch.setattr("bricksmith.runner.service.ledger_spark", lambda _context: session)
    return session


def test_apply_records_partial_periods_in_the_shared_table(
    tmp_path: Path, partial_ledger_table_spark: TableSpark
) -> None:
    root = write_project(tmp_path, SHARED)
    io = InMemoryTableIO()
    assert run_entrypoint(["--project", str(root), *ONLY, "--segment", "region=north"], table_io=io) == EXIT_OK
    assert partial_ledger_table_spark.rows[(TASK, APRIL)]["segments"] == '{"region": ["north"]}'
    assert not PartialLedger.of_project(root).path.exists()
    assert run_entrypoint(["--project", str(root), *ONLY], table_io=io) == EXIT_OK
    assert partial_ledger_table_spark.rows == {}


def test_the_table_name_maps_through_the_project_naming(tmp_path: Path, partial_ledger_table_spark: TableSpark) -> None:
    root = write_project(tmp_path, SHARED + '[mappings.catalogs]\nops = "ops_test"\n')
    args = ["--project", str(root), *ONLY, "--segment", "region=north"]
    assert run_entrypoint(args, table_io=InMemoryTableIO()) == EXIT_OK
    assert partial_ledger_table_spark.created == {"ops_test.state.partial_periods"}


class SessionIO(InMemoryTableIO):
    """In-memory I/O that carries a Spark session, like the Spark backend."""

    def __init__(self, session: TableSpark) -> None:
        super().__init__()
        self.session = session

    @property
    def spark(self) -> TableSpark:
        return self.session


def test_apply_reuses_the_session_of_the_table_io(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bricksmith.runner.service.ledger_spark", lambda _context: pytest.fail("new session"))
    root = write_project(tmp_path, SHARED)
    session = TableSpark()
    args = ["--project", str(root), *ONLY, "--segment", "region=north"]
    assert run_entrypoint(args, table_io=SessionIO(session)) == EXIT_OK
    assert (TASK, APRIL) in session.rows


class PresenceIO(InMemoryTableIO):
    """In-memory I/O whose every period slice holds rows."""

    def has_rows(self, physical: str, column: str, key: str) -> bool:  # noqa: ARG002 - inspector interface
        return True


def _share_entry(partial_ledger_table_spark: TableSpark) -> None:
    TablePartialLedger(LEDGER, partial_ledger_table_spark).save({entry(("north",)).key: entry(("north",))}, [])


def test_gaps_lists_partial_periods_from_the_shared_table(
    tmp_path: Path,
    partial_ledger_table_spark: TableSpark,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = write_project(tmp_path, SHARED)
    _share_entry(partial_ledger_table_spark)
    monkeypatch.setattr("bricksmith.runner.service.default_table_io", lambda _context: PresenceIO())
    assert main(["run", "gaps", "--project", str(root), "--period", "2026-04-01..2026-04-30", "--json"]) == EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["ledger"] == LEDGER
    assert out["partial"] == [{"period": APRIL, "physical": TASK, "segments": {"region": ["north"]}, "task_id": TASK}]


def test_gaps_names_the_json_ledger_without_the_setting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_project(tmp_path)
    monkeypatch.setattr("bricksmith.runner.service.default_table_io", lambda _context: PresenceIO())
    assert main(["run", "gaps", "--project", str(root), "--period", "2026-04-01..2026-04-30", "--json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["ledger"] == str(PartialLedger.of_project(root).path)


def test_skip_present_replans_a_period_the_shared_table_marks_partial(
    tmp_path: Path,
    partial_ledger_table_spark: TableSpark,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = write_project(tmp_path, SHARED)
    monkeypatch.setattr("bricksmith.runner.service.default_table_io", lambda _context: PresenceIO())
    args = ["run", "plan", "--project", str(root), *ONLY, "--skip-present", "--json"]
    assert main(args) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["entries"][0]["action"] == "skip"
    _share_entry(partial_ledger_table_spark)
    assert main(args) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["entries"][0]["action"] == "run"

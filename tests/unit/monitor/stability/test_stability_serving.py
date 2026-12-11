"""The ``serving`` declaration key and the stability serving tables written at the end of a run."""

from __future__ import annotations

import re
from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.serving import AUDIT_COLUMNS, KINDS, SERVING_VERSION
from bricksmith.monitor.stability import hook
from bricksmith.monitor.stability.config import parse_config
from bricksmith.monitor.stability.engine import Outcome
from bricksmith.monitor.stability.hook import Declaration, create_serving, resolve
from bricksmith.monitor.stability.serving import SERVING_COLUMNS, _selects, serving_statements
from bricksmith.monitor.stability.tables import VIEW_COLUMNS, to_frame, view_statements

if TYPE_CHECKING:
    from pathlib import Path

OUTPUTS = {"orders": "main.sales.orders"}
SCOPE = "main.sales"


class _Spark:
    def __init__(self, fail_on: str = "") -> None:
        self.statements: list[str] = []
        self.fail_on = fail_on

    def sql(self, statement: str) -> None:
        if statement.startswith("SHOW "):
            return
        if self.fail_on and self.fail_on in statement:
            msg = "no such table"
            raise RuntimeError(msg)
        self.statements.append(statement)


def _declaration(**extra: Any) -> Declaration:  # noqa: ANN401 - declaration options
    return resolve({"period": "month", **extra}, OUTPUTS)[0]


def test_serving_is_off_by_default_and_serialized_only_when_on() -> None:
    assert not parse_config({"period": "month"}).serving
    assert "serving" not in parse_config({"period": "month"}).to_dict()
    assert parse_config({"period": "month", "serving": True}).to_dict()["serving"] is True


def test_serving_must_be_true_or_false() -> None:
    with pytest.raises(MonitorError):
        parse_config({"period": "month", "serving": "yes"})


def test_serving_does_not_change_the_binning() -> None:
    assert (
        parse_config({"period": "month", "serving": True}).binning_fingerprint()
        == parse_config({"period": "month"}).binning_fingerprint()
    )


def test_the_contract_names_four_tables_with_the_audit_columns_last() -> None:
    assert tuple(SERVING_COLUMNS) == KINDS
    for columns in SERVING_COLUMNS.values():
        assert columns[-3:] == AUDIT_COLUMNS
    assert SERVING_COLUMNS["serving_status"][:-3] == VIEW_COLUMNS["datasets"]
    assert SERVING_COLUMNS["serving_incidents"][:-3] == VIEW_COLUMNS["incidents"]


def test_the_views_come_first_then_one_table_per_kind_stamped_with_version_run_and_time() -> None:
    statements = serving_statements(SCOPE, "stability_", "run-7", "2026-11-29T10:00:00+00:00")
    assert statements[: len(view_statements(SCOPE))] == view_statements(SCOPE)
    tables = statements[len(view_statements(SCOPE)) :]
    assert [re.match(r"CREATE OR REPLACE TABLE (\S+) AS", t).group(1) for t in tables] == [  # type: ignore[union-attr]
        f"{SCOPE}.stability_{kind}" for kind in KINDS
    ]
    for table in tables:
        assert f"{SERVING_VERSION} AS `serving_version`" in table
        assert "'run-7' AS `run_id`" in table
        assert "'2026-11-29T10:00:00+00:00' AS `served_at`" in table


def test_every_contract_column_is_selected() -> None:
    tables = serving_statements(SCOPE, "stability_", "r", "t")[len(view_statements(SCOPE)) :]
    for table, (kind, columns) in zip(tables, SERVING_COLUMNS.items(), strict=True):
        for column in columns[:-3]:
            assert re.search(rf"(?<![A-Za-z_])`?{column}`?(?![A-Za-z_])", table), (kind, column)


def test_a_declaration_with_serving_writes_the_views_and_tables() -> None:
    spark = _Spark()
    assert create_serving(spark, _declaration(serving=True), "run-1") == []
    assert len(spark.statements) == len(view_statements(SCOPE)) + len(KINDS)
    assert spark.statements[-1].startswith(f"CREATE OR REPLACE TABLE {SCOPE}.stability_serving_incidents")


def test_the_declared_scope_and_prefix_name_the_tables() -> None:
    spark = _Spark()
    create_serving(spark, _declaration(serving=True, scope="main.monitoring", prefix="st_"), "run-1")
    assert all("main.monitoring.st_" in s for s in spark.statements)


def test_without_serving_or_spark_nothing_runs() -> None:
    spark = _Spark()
    assert create_serving(spark, _declaration(), "run-1") == []
    assert create_serving(None, _declaration(serving=True), "run-1") == []
    assert spark.statements == []


def test_a_failed_statement_is_reported_and_the_rest_still_run() -> None:
    spark = _Spark(fail_on="serving_alerts")
    errors = create_serving(spark, _declaration(serving=True), "run-1")
    assert len(errors) == 1
    assert "serving_alerts" in errors[0]
    assert any("serving_incidents" in s for s in spark.statements)


def test_a_run_id_with_a_quote_is_refused_not_written() -> None:
    spark = _Spark()
    errors = create_serving(spark, _declaration(serving=True), "bad'run")
    assert errors
    assert spark.statements == []


SYNCED = ["lb.{schema}.{prefix}serving_status", "lb.{schema}.{prefix}serving_alerts"]


def test_serving_sync_lists_synced_tables_and_is_serialized_only_when_set() -> None:
    names = [n.format(schema="s", prefix="p_") for n in SYNCED]
    assert parse_config({"period": "month", "serving": True}).serving_sync == ()
    assert "serving_sync" not in parse_config({"period": "month", "serving": True}).to_dict()
    config = parse_config({"period": "month", "serving": True, "serving_sync": names})
    assert config.serving_sync == tuple(names)
    assert config.to_dict()["serving_sync"] == names
    assert config.binning_fingerprint() == parse_config({"period": "month"}).binning_fingerprint()


@pytest.mark.parametrize("value", [["lb.s"], "drop table", [1]])
def test_serving_sync_refuses_anything_but_synced_table_names(value: object) -> None:
    with pytest.raises(MonitorError, match=r"^stability: serving_sync must be a list of synced table names"):
        parse_config({"period": "month", "serving": True, "serving_sync": value})


def test_serving_sync_needs_serving() -> None:
    with pytest.raises(MonitorError, match="serving_sync needs serving: true"):
        parse_config({"period": "month", "serving_sync": ["lb.s.t"]})


def _ctx() -> Any:  # noqa: ANN401 - a task context fake
    return SimpleNamespace(execution=object())


def test_sync_serving_starts_the_declared_tables_and_reports_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook, "Clients", lambda _execution: SimpleNamespace(workspace=lambda: "ws"))
    started: list[tuple[str, ...]] = []

    def sync(names: tuple[str, ...], _workspace: object) -> list[str]:
        started.append(names)
        return [f"{names[0]}: refused"]

    monkeypatch.setattr(hook, "sync_after_serving", sync)
    assert hook.sync_serving(_declaration(serving=True), _ctx()) == []
    assert started == []
    errors = hook.sync_serving(_declaration(serving=True, serving_sync=["lb.s.t", "lb.s.u"]), _ctx())
    assert started == [("lb.s.t", "lb.s.u")]
    assert errors == ["lakebase sync lb.s.t: refused"]


def _store(spark: Any, root: Path) -> None:  # noqa: ANN401 - a local Spark session
    spark.sql("DROP DATABASE IF EXISTS sv_stab CASCADE")
    spark.sql(f"CREATE DATABASE sv_stab LOCATION '{root / 'db'}'")
    base = {"version": 1, "segment": "", "segment_label": "", "column": "", "metric": "row_count"}
    results = [
        {**base, "dataset": d, "period": p, "period_date": f"{p}-01", "value": 10.0, "status": s, "status_rank": r}
        for d, rows in (("a", (("2026-01", "green", 0), ("2026-02", "red", 2))), ("b", (("2026-01", "green", 0),)))
        for p, s, r in rows
    ]
    alerts = [
        {"dataset": "a", "alert_id": "a1", "version": 1, "kind": "light", "metric": "row_count", "column": "",
         "segment": "", "severity": "critical", "severity_rank": 2, "state": "open", "opened_period": "2026-02",
         "last_period": "2026-02", "last_status": "red", "last_value": 10.0, "updated_at": "2026-02-02"},
        {"dataset": "a", "alert_id": "a0", "version": 1, "kind": "light", "metric": "row_count", "column": "",
         "segment": "", "severity": "warning", "severity_rank": 1, "state": "closed", "opened_period": "2026-01",
         "last_period": "2026-01", "last_status": "yellow", "last_value": 9.0, "updated_at": "2026-01-02"},
    ]  # fmt: skip
    actions = [
        {"action_id": "x1", "dataset": "a", "alert_id": "a1", "action": "analysis", "author": "me",
         "created_at": "2026-02-03"},
    ]  # fmt: skip
    binnings = [
        {"dataset": d, "version": 1, "created_at": "2026-01-01"} for d in ("a", "b")
    ]  # fmt: skip
    runs = [
        {"run_id": "r1", "dataset": d, "status": "ok", "gate": "pass", "started_at": "2026-02-02",
         "finished_at": "2026-02-02"}
        for d in ("a", "b")
    ]  # fmt: skip
    for kind, rows in (
        ("results", results), ("alerts", alerts), ("actions", actions), ("binnings", binnings), ("runs", runs),
        ("marks", []),
    ):  # fmt: skip
        to_frame(spark, kind, rows).write.saveAsTable(f"sv_stab.stability_{kind}", path=str(root / kind))


def test_the_serving_selects_count_what_the_views_count(local_spark: Any, tmp_path: Path) -> None:  # noqa: ANN401
    spark = local_spark
    _store(spark, tmp_path)
    for statement in view_statements("sv_stab"):
        spark.sql(statement)
    selects = _selects("sv_stab", "stability_")
    expected = {
        "serving_status": "datasets",
        "serving_alerts": "open_alerts",
        "serving_incidents": "incidents",
    }
    for kind, view in expected.items():
        assert spark.sql(selects[kind]).count() == spark.table(f"sv_stab.stability_{view}").count() > 0, kind
    index = spark.sql(selects["serving_series_index"]).collect()
    assert [(r["dataset"], r["points"], r["latest_status"]) for r in sorted(index, key=lambda r: r["dataset"])] == [
        ("a", 2, "red"),
        ("b", 1, "green"),
    ]
    assert spark.sql(selects["serving_alerts"]).count() == 1


class _Store:
    def __init__(self, *_: object) -> None:
        pass

    def exists(self, _kind: str) -> bool:
        return True


def _run_with(monkeypatch: pytest.MonkeyPatch, *, serving_errors: list[str], sync: list[str]) -> Outcome:
    """Run one declaration's check with Spark present, its storage faked, serving and the sync returning the given."""
    started: list[tuple[str, ...]] = []
    monkeypatch.setattr(hook, "_IOStore", _Store)
    monkeypatch.setattr(hook, "_write", lambda *_a: None)
    monkeypatch.setattr(hook, "create_views", lambda *_a: [])
    monkeypatch.setattr(hook, "create_serving", lambda *_a: serving_errors)
    monkeypatch.setattr(hook, "Clients", lambda _execution: SimpleNamespace(workspace=lambda: "ws"))
    monkeypatch.setattr(hook, "sync_after_serving", lambda names, _ws: started.append(names) or sync)
    result = SimpleNamespace(tables={}, notifications=[], outcome=Outcome(dataset="orders", status="ok", message="ok"))
    monkeypatch.setattr(hook, "check", lambda *_a, **_k: result)
    ctx = SimpleNamespace(
        io=SimpleNamespace(read=lambda _p: object(), spark=object()), task_id="t", reprocess=None, execution=object()
    )
    declaration = _declaration(serving=True, serving_sync=["lb.s.t"])
    outcome = hook._check_one(ctx, replace(declaration, tables={}), "run-1", None, None)  # noqa: SLF001  # pyright: ignore[reportArgumentType]
    assert started == ([] if serving_errors else [("lb.s.t",)])
    return outcome


def test_a_failed_sync_is_reported_in_the_outcome_without_failing_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    outcome = _run_with(monkeypatch, serving_errors=[], sync=["lb.s.t: pipeline busy"])
    assert outcome.status == "ok"
    assert outcome.message == "ok (lakebase sync lb.s.t: pipeline busy)"
    assert _run_with(monkeypatch, serving_errors=[], sync=[]).message == "ok"


def test_no_sync_starts_when_the_serving_tables_were_not_written(monkeypatch: pytest.MonkeyPatch) -> None:
    outcome = _run_with(monkeypatch, serving_errors=["boom"], sync=["never"])
    assert outcome.message == "ok (serving not written: boom)"

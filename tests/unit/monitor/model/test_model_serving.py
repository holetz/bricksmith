"""The model ``serving`` declaration key and the model serving tables written at the end of a run."""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.model import hook, parse_config
from bricksmith.monitor.model.engine import Outcome
from bricksmith.monitor.model.hook import Declaration, create_serving, resolve
from bricksmith.monitor.model.serving import SERVING_COLUMNS, _selects, serving_statements
from bricksmith.monitor.model.tables import ACTIONS, ALERTS, RESULTS, RUNS, SCHEMAS, to_frame, view_statements
from bricksmith.monitor.model.tables import KINDS as TABLE_KINDS
from bricksmith.monitor.serving import AUDIT_COLUMNS, KINDS, SERVING_VERSION

if TYPE_CHECKING:
    from pathlib import Path

SCOPE = "main.scores"
OUTPUTS = {"churn": "main.scores.churn"}
BASE = {
    "model": "churn",
    "period": "month",
    "score": "score",
    "sample": "sample",
    "references": {"development": {"sample": "dev"}, "out_of_time": {"start": "2025-07", "end": "2025-09"}},
}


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
    return resolve({**BASE, **extra}, OUTPUTS)[0]


def test_serving_is_off_by_default_and_serialized_only_when_on() -> None:
    assert not parse_config(BASE).serving
    assert "serving" not in parse_config(BASE).to_dict()
    assert parse_config({**BASE, "serving": True}).to_dict()["serving"] is True


def test_serving_must_be_true_or_false() -> None:
    with pytest.raises(MonitorError):
        parse_config({**BASE, "serving": "yes"})


def test_serving_does_not_change_the_binning() -> None:
    assert parse_config({**BASE, "serving": True}).binning_fingerprint() == parse_config(BASE).binning_fingerprint()


def test_the_contract_names_four_tables_with_the_audit_columns_last() -> None:
    assert tuple(SERVING_COLUMNS) == KINDS
    for columns in SERVING_COLUMNS.values():
        assert columns[-3:] == AUDIT_COLUMNS
    assert SERVING_COLUMNS["serving_alerts"][:-3] == tuple(c for c in SCHEMAS[ALERTS] if c != "run_id")
    for columns in SERVING_COLUMNS.values():
        assert len(set(columns)) == len(columns), "a serving table cannot repeat a column name"


def test_only_the_views_the_tables_read_are_created_then_the_four_tables_stamped() -> None:
    statements = serving_statements(SCOPE, "model_monitoring_", "run-7", "2026-11-29T10:00:00+00:00")
    heads = [re.match(r"CREATE OR REPLACE (?:VIEW|TABLE) (\S+) AS", s).group(1) for s in statements]  # type: ignore[union-attr]
    prefix = f"{SCOPE}.model_monitoring_"
    assert heads == [
        f"{prefix}latest", f"{prefix}model_status", f"{prefix}open_alerts", *(f"{prefix}{k}" for k in KINDS)
    ]  # fmt: skip
    views = {s for s in view_statements(SCOPE) if s.split(" AS", 1)[0].rsplit(" ", 1)[-1] in heads}
    assert set(statements[:3]) == views
    for table in statements[3:]:
        assert f"{SERVING_VERSION} AS `serving_version`" in table
        assert "'run-7' AS `run_id`" in table


def test_every_contract_column_is_selected() -> None:
    tables = serving_statements(SCOPE, "model_monitoring_", "r", "t")[3:]
    for table, (kind, columns) in zip(tables, SERVING_COLUMNS.items(), strict=True):
        for column in columns[:-3]:
            assert re.search(rf"(?<![A-Za-z_])`?{column}`?(?![A-Za-z_])", table), (kind, column)


def test_a_declaration_with_serving_writes_the_views_and_tables() -> None:
    spark = _Spark()
    assert create_serving(spark, _declaration(serving=True), "run-1") == []
    assert len(spark.statements) == 3 + len(KINDS)
    assert spark.statements[-1].startswith(f"CREATE OR REPLACE TABLE {SCOPE}.model_monitoring_serving_incidents")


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
    assert create_serving(spark, _declaration(serving=True), "bad'run")
    assert spark.statements == []


SYNCED = ["lb.{schema}.{prefix}serving_status", "lb.{schema}.{prefix}serving_alerts"]


def test_serving_sync_lists_synced_tables_and_is_serialized_only_when_set() -> None:
    names = [n.format(schema="s", prefix="p_") for n in SYNCED]
    assert parse_config({**BASE, "serving": True}).serving_sync == ()
    assert "serving_sync" not in parse_config({**BASE, "serving": True}).to_dict()
    config = parse_config({**BASE, "serving": True, "serving_sync": names})
    assert config.serving_sync == tuple(names)
    assert config.to_dict()["serving_sync"] == names
    assert config.binning_fingerprint() == parse_config(BASE).binning_fingerprint()


@pytest.mark.parametrize("value", [["lb.s"], "drop table", [1]])
def test_serving_sync_refuses_anything_but_synced_table_names(value: object) -> None:
    with pytest.raises(MonitorError, match=r"^model_monitoring: serving_sync must be a list of synced table names"):
        parse_config({**BASE, "serving": True, "serving_sync": value})


def test_serving_sync_needs_serving() -> None:
    with pytest.raises(MonitorError, match="serving_sync needs serving: true"):
        parse_config({**BASE, "serving_sync": ["lb.s.t"]})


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
    spark.sql("DROP DATABASE IF EXISTS sv_model CASCADE")
    spark.sql(f"CREATE DATABASE sv_model LOCATION '{root / 'db'}'")
    runs = [
        {"run_id": "r1", "model": m, "model_version": "1", "status": "success", "started_at": "2026-02-02",
         "finished_at": "2026-02-02"}
        for m in ("m1", "m2")
    ]  # fmt: skip
    results = [
        {"model": m, "model_version": "1", "run_id": "r1", "monitoring_period": p, "data_period": p,
         "period_date": f"{p}-01", "segment": "", "column": "", "metric": "psi", "family": "score_psi",
         "value": 0.3, "light": light, "light_rank": rank}
        for m, rows in (("m1", (("2026-01", "green", 0), ("2026-02", "red", 2))), ("m2", (("2026-01", "green", 0),)))
        for p, light, rank in rows
    ]  # fmt: skip
    alert = {
        "model": "m1", "model_version": "1", "run_id": "r1", "alert_id": "a1", "monitoring_period": "2026-02",
        "data_period": "2026-02", "segment": "", "column": "", "metric": "psi", "light": "red",
        "severity": "critical", "severity_rank": 2, "state": "open", "opened_period": "2026-02",
        "created_at": "2026-02-02",
    }  # fmt: skip
    closed = {**alert, "model": "m2", "alert_id": "a0", "state": "closed", "severity": "warning", "severity_rank": 1}
    closed.update(monitoring_period="2026-01", opened_period="2026-01")
    for kind, rows in (
        (RUNS, runs), (RESULTS, results), (ALERTS, [alert, closed]), (ACTIONS, []), ("details", []),
    ):  # fmt: skip
        to_frame(spark, kind, rows).write.saveAsTable(f"sv_model.model_monitoring_{kind}", path=str(root / kind))


def test_the_serving_selects_count_what_the_views_count(local_spark: Any, tmp_path: Path) -> None:  # noqa: ANN401
    spark = local_spark
    _store(spark, tmp_path)
    for statement in view_statements("sv_model"):
        spark.sql(statement)
    selects = _selects("sv_model", "model_monitoring_")
    status = spark.sql(selects["serving_status"]).collect()
    assert sorted((r["model"], r["monitoring_period"], r["light"], r["open_alerts"]) for r in status) == [
        ("m1", "2026-02", "red", 1),
        ("m2", "2026-01", "green", 0),
    ]
    assert spark.sql(selects["serving_alerts"]).count() == spark.table("sv_model.model_monitoring_open_alerts").count()
    assert spark.sql(selects["serving_alerts"]).count() == 1
    index = spark.sql(selects["serving_series_index"]).collect()
    assert sorted((r["model"], r["points"], r["latest_light"]) for r in index) == [("m1", 2, "red"), ("m2", 1, "green")]
    incidents = spark.sql(selects["serving_incidents"]).collect()
    assert sorted((r["model"], r["alerts"], r["open_alerts"]) for r in incidents) == [("m1", 1, 1), ("m2", 1, 0)]


def _run_with(monkeypatch: pytest.MonkeyPatch, *, serving_errors: list[str], sync: list[str]) -> Outcome:
    """Run one declaration's check with Spark present, its storage faked, serving and the sync returning the given."""
    started: list[tuple[str, ...]] = []
    monkeypatch.setattr(hook, "_IOStore", lambda *_a: object())
    monkeypatch.setattr(hook, "_write", lambda *_a: None)
    monkeypatch.setattr(hook, "input_version", lambda *_a: "")
    monkeypatch.setattr(hook, "create_serving", lambda *_a: serving_errors)
    monkeypatch.setattr(hook, "Clients", lambda _execution: SimpleNamespace(workspace=lambda: "ws"))
    monkeypatch.setattr(hook, "sync_after_serving", lambda names, _ws: started.append(names) or sync)
    result = SimpleNamespace(
        tables={key: [] for key in TABLE_KINDS}, outcome=Outcome(model="churn", status="ok", message="ok")
    )
    monkeypatch.setattr(hook, "check", lambda *_a, **_k: result)
    ctx = SimpleNamespace(io=SimpleNamespace(read=lambda _p: object(), spark=object()), task_id="t", execution=object())
    declaration = _declaration(serving=True, serving_sync=["lb.s.t"])
    outcome = hook._check_one(ctx, declaration, "run-1")  # noqa: SLF001  # pyright: ignore[reportArgumentType]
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

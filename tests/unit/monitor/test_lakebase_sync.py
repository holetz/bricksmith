"""The model-agnostic snapshot sync of the Lakebase synced tables that copy the serving tables."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.lakebase import sync_after_serving, sync_tables, synced_names


class _MissingError(Exception):
    pass


class _Database:
    def __init__(self, tables: dict[str, Any]) -> None:
        self.tables, self.asked = tables, []

    def get_synced_database_table(self, name: str) -> Any:  # noqa: ANN401 - an SDK object
        self.asked.append(name)
        if name not in self.tables:
            msg = f"{name} not found"
            raise _MissingError(msg)
        return SimpleNamespace(data_synchronization_status=SimpleNamespace(pipeline_id=self.tables[name]))


class _Postgres:
    def __init__(self, tables: dict[str, Any]) -> None:
        self.tables, self.asked = tables, []

    def get_synced_table(self, name: str) -> Any:  # noqa: ANN401 - an SDK object
        self.asked.append(name)
        if name not in self.tables:
            msg = f"{name} not found"
            raise _MissingError(msg)
        return SimpleNamespace(status=SimpleNamespace(pipeline_id=self.tables[name]))


class _Pipelines:
    def __init__(self, refuse: str = "") -> None:
        self.started: list[str] = []
        self.refuse = refuse

    def start_update(self, pipeline_id: str) -> None:
        if pipeline_id == self.refuse:
            msg = "an update is already running"
            raise RuntimeError(msg)
        self.started.append(pipeline_id)


def _workspace(provisioned: dict[str, Any] | None = None, autoscaling: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
    return SimpleNamespace(
        database=_Database(provisioned or {}), postgres=_Postgres(autoscaling or {}), pipelines=_Pipelines()
    )


def test_a_provisioned_table_starts_its_pipeline() -> None:
    ws = _workspace(provisioned={"lb.sales.stability_serving_status": "p-1"})
    assert sync_tables(ws, ["lb.sales.stability_serving_status"]) == []
    assert ws.pipelines.started == ["p-1"]
    assert ws.postgres.asked == []


def test_an_autoscaling_table_is_read_through_the_postgres_api() -> None:
    ws = _workspace(autoscaling={"synced_tables/lb.sales.stability_serving_alerts": "p-2"})
    assert sync_tables(ws, ["lb.sales.stability_serving_alerts"]) == []
    assert ws.pipelines.started == ["p-2"]
    assert ws.database.asked == ["lb.sales.stability_serving_alerts"]


def test_every_table_starts_once_in_order() -> None:
    ws = _workspace(provisioned={"a.b.c": "p-1"}, autoscaling={"synced_tables/a.b.d": "p-2"})
    assert sync_tables(ws, ["a.b.c", "a.b.d"]) == []
    assert ws.pipelines.started == ["p-1", "p-2"]


def test_a_missing_table_is_reported_with_both_models_and_the_rest_still_syncs() -> None:
    ws = _workspace(provisioned={"a.b.c": "p-1"})
    failed = sync_tables(ws, ["a.b.x", "a.b.c"])
    assert len(failed) == 1
    assert failed[0].startswith("a.b.x: provisioned:")
    assert "autoscaling:" in failed[0]
    assert ws.pipelines.started == ["p-1"]


def test_a_table_without_a_pipeline_yet_is_reported() -> None:
    ws = _workspace(provisioned={"a.b.c": None})
    (failed,) = sync_tables(ws, ["a.b.c"])
    assert "no pipeline yet" in failed
    assert ws.pipelines.started == []


def test_a_refused_update_is_reported_not_raised() -> None:
    ws = _workspace(provisioned={"a.b.c": "p-1"})
    ws.pipelines = _Pipelines(refuse="p-1")
    assert sync_tables(ws, ["a.b.c"]) == ["a.b.c: an update is already running"]


def test_nothing_declared_builds_no_client() -> None:
    assert sync_after_serving(()) == []


def test_sync_after_serving_uses_the_given_client() -> None:
    ws = _workspace(provisioned={"a.b.c": "p-1"})
    assert sync_after_serving(("a.b.c",), ws) == []
    assert ws.pipelines.started == ["p-1"]


def test_sync_after_serving_reports_a_client_that_cannot_be_built(monkeypatch: pytest.MonkeyPatch) -> None:
    from bricksmith import clients  # noqa: PLC0415 - patched where the sync imports it

    def refuse(module: str, extra: str) -> Any:  # noqa: ANN401
        msg = f"{module} needs {extra}"
        raise RuntimeError(msg)

    monkeypatch.setattr(clients, "import_extra", refuse)
    assert sync_after_serving(("a.b.c",)) == ["lakebase sync: databricks.sdk needs sdk"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ()),
        ("a.b.c", ("a.b.c",)),
        (["a.b.c", "a.b.d", "a.b.c"], ("a.b.c", "a.b.d")),
    ],
)
def test_synced_names_accepts_full_names(value: object, expected: tuple[str, ...]) -> None:
    assert synced_names(value) == expected


@pytest.mark.parametrize("value", [["a.b"], ["a.b.c; drop"], [1], {"a": "b"}, ["a.b.c.d"]])
def test_synced_names_refuses_anything_else(value: object) -> None:
    with pytest.raises(MonitorError, match="serving_sync must be a list of synced table names"):
        synced_names(value)

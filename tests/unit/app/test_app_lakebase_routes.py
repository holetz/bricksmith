"""The app over the Lakebase accelerator: serving reads from Lakebase, fallback, sync after writes, the route."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Self

import psycopg
from starlette.testclient import TestClient

from bricksmith.app.cache import ReadCache
from bricksmith.app.lakebase import Accelerator, Pools, Store
from bricksmith.app.server import create_app
from bricksmith.monitor.model.ops import ModelOperations
from bricksmith.monitor.stability.ops import Operations

if TYPE_CHECKING:
    from collections.abc import Mapping

HOST = "localhost:8765"
NOW = "2026-02-01T00:00:00+00:00"
STORE = Store(host="lakebase.example", database="databricks_postgres", schema="mon")


class _Warehouse:
    """The warehouse: every statement recorded; status and alerts answered with ``source: warehouse``."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401, ARG002
        self.calls.append(statement)
        if statement.startswith("SELECT MAX("):
            return [{"latest": "w1"}]
        if "serving_status" in statement or "serving_alerts" in statement:
            return [{"dataset": "orders", "alert_id": "a1", "source": "warehouse"}]
        return []


class _Lakebase:
    """A fake pool over the synced tables: status and alerts answered with ``source: lakebase``, or a failure."""

    def __init__(self) -> None:
        self.executed: list[str] = []
        self.down = False
        self.served_at = "2026-02-01T00:00:00"

    def connection(self) -> Self:
        return self

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, text: str, params: dict[str, Any]) -> Any:  # noqa: ANN401, ARG002
        self.executed.append(text)
        if self.down:
            msg = "connection refused"
            raise psycopg.OperationalError(msg)
        if text.startswith("SELECT MAX("):
            return _Cursor(["latest"], [(self.served_at,)])
        return _Cursor(["dataset", "alert_id", "source"], [("orders", "a1", "lakebase")])


class _Cursor:
    def __init__(self, columns: list[str], rows: list[tuple]) -> None:
        self.description = [SimpleNamespace(name=c) for c in columns]
        self.rows = rows

    def fetchall(self) -> list[tuple]:
        return self.rows


class _Setup:
    def __init__(self, *, cache: bool = False) -> None:
        self.warehouse, self.lakebase, self.synced, self.users = _Warehouse(), _Lakebase(), [], []
        self.accelerator = Accelerator(
            STORE,
            pools=Pools(STORE, opener=self._open),
            sync=lambda: self.synced.append(1) or [],
            spawn=lambda job: job(),
            debounce_seconds=0,
        )

        def ops_for(token: str | None) -> Mapping[str, Any]:
            monitors = {
                "stability": Operations(self.warehouse, "main.mon", now=lambda: NOW, serving=True),
                "model": ModelOperations(self.warehouse, "main.mon", now=lambda: NOW, serving=True),
            }
            return self.accelerator.wrap(monitors, f"{token}@example.com", lambda: "credential")

        store = ReadCache(spawn=lambda job: job(), probe_seconds=0) if cache else None
        app = create_app(
            ops_for, allowed_hosts=(HOST,), clock=lambda: NOW, lakebase=self.accelerator, cache=store,
            on_behalf_of=True,
        )  # fmt: skip
        self.client = TestClient(app, base_url=f"http://{HOST}")

    def _open(self, store: Store, user: str, credential: Any) -> _Lakebase:  # noqa: ANN401, ARG002
        self.users.append(user)
        return self.lakebase


WHO = {"x-forwarded-access-token": "ana", "x-forwarded-email": "ana@example.com"}


def test_the_serving_reads_come_from_lakebase() -> None:
    setup = _Setup()
    status = setup.client.get("/api/stability/status", headers=WHO)
    assert status.status_code == 200 and status.json()["status"][0]["source"] == "lakebase"
    alerts = setup.client.get("/api/model/alerts", headers=WHO)
    assert alerts.status_code == 200 and alerts.json()["alerts"][0]["source"] == "lakebase"
    assert all('FROM "mon".' in text for text in setup.lakebase.executed)
    assert not any("serving_status" in s or "serving_alerts" in s for s in setup.warehouse.calls)
    assert setup.users == ["ana@example.com"]


def test_the_history_reads_stay_on_the_warehouse() -> None:
    setup = _Setup()
    assert setup.client.get("/api/stability/actions", headers=WHO).status_code == 200
    assert setup.client.get("/api/stability/runs", headers=WHO).status_code == 200
    assert setup.lakebase.executed == []
    assert any("stability_actions" in s for s in setup.warehouse.calls)


def test_lakebase_down_is_answered_by_the_warehouse_and_reported() -> None:
    setup = _Setup()
    setup.lakebase.down = True
    status = setup.client.get("/api/stability/status", headers=WHO)
    assert status.status_code == 200 and status.json()["status"][0]["source"] == "warehouse"
    report = setup.client.get("/api/lakebase", headers=WHO).json()["lakebase"]
    assert report["enabled"] and report["fallbacks"] == 1 and report["reads"] == 0
    assert report["last_error"] == "connection refused"
    assert report["host"] == "lakebase.example" and "credential" not in str(report)


def test_a_decision_starts_the_sync() -> None:
    setup = _Setup()
    body = {"name": "orders", "alert_id": "a1", "action": "analysis", "reason": "looking"}
    reply = setup.client.post("/api/stability/action", json=body, headers=WHO)
    assert reply.status_code == 200, reply.text
    assert setup.synced == [1]
    assert any(s.startswith("INSERT INTO main.mon.stability_actions") for s in setup.warehouse.calls)
    assert setup.client.get("/api/lakebase", headers=WHO).json()["lakebase"]["syncs"] == 1


def test_a_read_starts_no_sync() -> None:
    setup = _Setup()
    setup.client.get("/api/stability/status", headers=WHO)
    assert setup.synced == []


def test_the_cache_version_moves_when_lakebase_is_synced() -> None:
    setup = _Setup(cache=True)
    first = setup.client.get("/api/stability/status", headers=WHO)
    assert first.headers["x-cache"] == "miss"
    assert setup.client.get("/api/stability/status", headers=WHO).headers["x-cache"] == "hit"
    setup.lakebase.served_at = "2026-02-02T00:00:00"
    assert setup.client.get("/api/stability/status", headers=WHO).headers["x-cache"] != "hit"


def test_without_the_accelerator_the_route_says_so() -> None:
    app = create_app(lambda _token: {}, allowed_hosts=(HOST,), clock=lambda: NOW)
    reply = TestClient(app, base_url=f"http://{HOST}").get("/api/lakebase")
    assert reply.status_code == 200 and reply.json() == {"lakebase": {"enabled": False}}

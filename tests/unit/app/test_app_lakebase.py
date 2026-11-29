"""The Lakebase read accelerator: store, minters, rotating credential, pools, translation, fallback and sync."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Self

import psycopg
import pytest

from bricksmith.app import lakebase
from bricksmith.app.lakebase import (
    MAX_LIFETIME,
    Accelerated,
    Accelerator,
    LakebaseError,
    Metrics,
    Pools,
    PostgresSql,
    Store,
    autoscaling_minter,
    open_pool,
    provisioned_minter,
    rotating_connection,
    served_tables,
    translate,
)
from bricksmith.monitor.model.ops import ModelOperations
from bricksmith.monitor.stability.ops import Operations

STORE = Store(host="instance.database.example", database="databricks_postgres", schema="sales")
TABLES = served_tables("main.sales", "stability_", "sales")


class _Counter:
    def __init__(self, prefix: str = "token") -> None:
        self.prefix, self.calls = prefix, 0

    def __call__(self) -> str:
        self.calls += 1
        return f"{self.prefix}-{self.calls}"


# --- store and minters ---------------------------------------------------------------------------------------------


def test_the_store_gives_each_user_their_connection_without_a_password() -> None:
    assert STORE.conninfo("ana@example.com") == {
        "host": "instance.database.example", "port": 5432, "dbname": "databricks_postgres",
        "user": "ana@example.com", "sslmode": "require",
    }  # fmt: skip


@pytest.mark.parametrize(
    ("host", "database", "schema"), [("", "db", "s"), ("h", " ", "s"), ("h", "db", "s;drop"), ("h", "db", "")]
)
def test_the_store_refuses_a_blank_host_or_database_and_a_bad_schema(host: str, database: str, schema: str) -> None:
    with pytest.raises(LakebaseError):
        Store(host=host, database=database, schema=schema)


def test_the_provisioned_minter_asks_the_instance_with_a_fresh_request_id() -> None:
    asked: list[dict[str, Any]] = []

    def generate(**kwargs: Any) -> Any:  # noqa: ANN401
        asked.append(kwargs)
        return SimpleNamespace(token=f"t{len(asked)}")

    mint = provisioned_minter(SimpleNamespace(database=SimpleNamespace(generate_database_credential=generate)), "inst")
    assert (mint(), mint()) == ("t1", "t2")
    assert [a["instance_names"] for a in asked] == [["inst"], ["inst"]]
    assert asked[0]["request_id"] != asked[1]["request_id"]


def test_the_autoscaling_minter_asks_the_endpoint() -> None:
    asked: list[str] = []

    def generate(endpoint: str) -> Any:  # noqa: ANN401
        asked.append(endpoint)
        return SimpleNamespace(token="t")  # noqa: S106 - a fake credential

    endpoint = "projects/p/branches/production/endpoints/primary"
    mint = autoscaling_minter(
        SimpleNamespace(postgres=SimpleNamespace(generate_database_credential=generate)), endpoint
    )
    assert mint() == "t"
    assert asked == [endpoint]


# --- the rotating credential and the pools -------------------------------------------------------------------------


def test_every_connect_mints_a_fresh_password(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []

    def connect(cls: type, conninfo: str = "", **kwargs: Any) -> Any:  # noqa: ANN401
        seen.append({"class": cls, "conninfo": conninfo, **kwargs})
        return SimpleNamespace()

    monkeypatch.setattr(psycopg.Connection, "connect", classmethod(connect))
    mint = _Counter()
    connection = rotating_connection(mint)
    assert issubclass(connection, psycopg.Connection)
    connection.connect("", user="ana@example.com", host="h")
    connection.connect("", user="ana@example.com", host="h")
    assert [s["password"] for s in seen] == ["token-1", "token-2"]
    assert all(s["class"] is connection and s["user"] == "ana@example.com" for s in seen)


def test_the_pool_is_lazy_and_its_connections_live_less_than_the_credential() -> None:
    mint = _Counter()
    pool = open_pool(STORE, "ana@example.com", mint)
    try:
        assert pool.min_size == 0 and pool.max_size == 4
        assert pool.max_lifetime == MAX_LIFETIME < 3600
        assert issubclass(pool.connection_class, psycopg.Connection)
        assert pool.kwargs["user"] == "ana@example.com" and pool.kwargs["dbname"] == "databricks_postgres"
        assert "password" not in pool.kwargs
        assert mint.calls == 0  # nothing connected yet
    finally:
        pool.close()


class _Pool:
    def __init__(self, store: Store, user: str, credential: Any) -> None:  # noqa: ANN401
        self.store, self.user, self.credential, self.closed = store, user, credential, False

    def close(self) -> None:
        self.closed = True


def test_one_pool_per_user_and_the_latest_minter_wins() -> None:
    pools = Pools(STORE, opener=_Pool)
    ana = pools.get("ana", lambda: "old")
    assert pools.get("ana", lambda: "new") is ana
    assert ana.credential() == "new"
    bob = pools.get("bob", lambda: "b")
    assert bob is not ana and bob.user == "bob"


def test_the_least_recently_used_pool_is_closed_at_the_cap() -> None:
    pools = Pools(STORE, max_users=2, opener=_Pool)
    ana, bob = pools.get("ana", str), pools.get("bob", str)
    pools.get("ana", str)
    carl = pools.get("carl", str)
    assert bob.closed and not ana.closed and not carl.closed
    pools.close()
    assert ana.closed and carl.closed


def test_a_pool_needs_a_user() -> None:
    with pytest.raises(LakebaseError, match="Postgres user"):
        Pools(STORE, opener=_Pool).get("", str)


# --- translation and the runner ------------------------------------------------------------------------------------


def test_the_served_tables_map_the_scope_to_the_postgres_schema() -> None:
    assert TABLES["main.sales.stability_serving_status"] == '"sales"."stability_serving_status"'
    assert len(TABLES) == 4
    with pytest.raises(LakebaseError):
        served_tables("main.sales", "x-", "sales")


def test_a_served_read_becomes_postgres() -> None:
    statement = (
        "SELECT `dataset`, `alert_id` FROM main.sales.stability_serving_alerts WHERE `dataset` = :dataset"
        " ORDER BY `severity_rank` DESC, `alert_id` LIMIT 5000"
    )
    assert translate(statement, TABLES) == (
        'SELECT "dataset", "alert_id" FROM "sales"."stability_serving_alerts" WHERE "dataset" = %(dataset)s'
        ' ORDER BY "severity_rank" DESC, "alert_id" LIMIT 5000'
    )


def test_a_percent_sign_is_escaped() -> None:
    statement = "SELECT `a` FROM main.sales.stability_serving_status WHERE `a` = '%'"
    assert "'%%'" in translate(statement, TABLES)


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO main.sales.stability_serving_status (`a`) VALUES (:a)",
        "SELECT `a` FROM main.sales.stability_actions",
        "SELECT `a` FROM main.sales.stability_serving_status s JOIN main.sales.stability_actions a ON 1 = 1",
        "SELECT `a` FROM main.sales.stability_serving_status; DROP TABLE x",
        "SELECT 1",
    ],
)
def test_anything_but_a_single_served_select_is_refused(statement: str) -> None:
    with pytest.raises(LakebaseError):
        translate(statement, TABLES)


class _Cursor:
    def __init__(self, columns: list[str], rows: list[tuple]) -> None:
        self.description = [SimpleNamespace(name=c) for c in columns]
        self.rows = rows

    def fetchall(self) -> list[tuple]:
        return self.rows


class _Connection:
    def __init__(self, db: _Postgres) -> None:
        self.db = db

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, text: str, params: dict[str, Any]) -> _Cursor:
        self.db.executed.append((text, params))
        if self.db.fail:
            raise psycopg.OperationalError(self.db.fail)
        return self.db.answer(text)


class _Postgres:
    """A fake pool: every statement recorded, answered by a function of the text."""

    def __init__(self, answer: Any = None, fail: str = "") -> None:  # noqa: ANN401
        self.executed: list[tuple[str, dict[str, Any]]] = []
        self.answer = answer or (lambda _text: _Cursor(["n"], [(1,)]))
        self.fail = fail

    def connection(self) -> _Connection:
        return _Connection(self)


def test_the_runner_returns_rows_with_text_values() -> None:
    row = (None, "x", True, 3, Decimal("0.25"), 0.5, dt.date(2026, 5, 1), dt.datetime(2026, 5, 1, 10, 0, tzinfo=dt.UTC))
    columns = ["none", "text", "flag", "count", "share", "value", "day", "at"]
    db = _Postgres(lambda _text: _Cursor(columns, [row]))
    rows = PostgresSql(db, TABLES).run("SELECT `a` FROM main.sales.stability_serving_status WHERE `a` = :a", {"a": "1"})
    assert rows == [{"none": None, "text": "x", "flag": "true", "count": "3", "share": "0.25", "value": "0.5",
                     "day": "2026-05-01", "at": "2026-05-01T10:00:00+00:00"}]  # fmt: skip
    assert db.executed == [('SELECT "a" FROM "sales"."stability_serving_status" WHERE "a" = %(a)s', {"a": "1"})]


def test_the_runner_refuses_before_connecting() -> None:
    db = _Postgres()
    with pytest.raises(LakebaseError):
        PostgresSql(db, TABLES).run("SELECT `a` FROM main.sales.stability_runs")
    assert db.executed == []


@pytest.mark.parametrize(
    ("ops_class", "prefix", "entity"),
    [(Operations, "stability_", "orders"), (ModelOperations, "model_monitoring_", "churn")],
)
def test_every_serving_read_of_both_monitors_translates(ops_class: Any, prefix: str, entity: str) -> None:  # noqa: ANN401
    db = _Postgres()
    sql = PostgresSql(db, served_tables("main.sales", prefix, "sales"))
    ops = ops_class(sql, "main.sales", prefix=prefix, serving=True)
    ops.status()
    for read in ("alerts", "incidents", "series_index"):
        getattr(ops, read)(entity)
        getattr(ops, read)()
    assert len(db.executed) == 7
    assert all(f'FROM "sales"."{prefix}serving_' in text and "`" not in text for text, _ in db.executed)
    assert db.executed[1][1] == {("dataset" if prefix == "stability_" else "model"): entity}


# --- the accelerated operations ------------------------------------------------------------------------------------


class _Ops:
    """Operations answering every read with their source's name; ``fail`` reads raise."""

    def __init__(self, source: str, fail: tuple[str, ...] = (), version: str = "w1") -> None:
        self.source, self.fail, self._version, self.decided = source, fail, version, []

    def _rows(self, read: str, *args: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if read in self.fail:
            msg = f"{self.source} {read} unavailable"
            raise RuntimeError(msg)
        return [{"source": self.source, "read": read, "args": list(args)}]

    def status(self) -> list[dict[str, Any]]:
        return self._rows("status")

    def alerts(self, name: str | None = None, /) -> list[dict[str, Any]]:
        return self._rows("alerts", name)

    def incidents(self, name: str | None = None, /) -> list[dict[str, Any]]:
        return self._rows("incidents", name)

    def series_index(self, name: str | None = None, /) -> list[dict[str, Any]]:
        return self._rows("series_index", name)

    def actions(self, name: str | None = None, /) -> list[dict[str, Any]]:
        return self._rows("actions", name)

    def runs(self, name: str | None = None, /, limit: int = 20) -> list[dict[str, Any]]:
        return self._rows("runs", name, limit)

    def series(self, name: str) -> list[dict[str, Any]]:
        return self._rows("series", name)

    def decide(self, name: str, /, **fields: str) -> dict[str, Any]:
        self.decided.append((name, fields))
        return {"name": name, **fields}

    def version(self) -> str:
        return self._version


def _accelerated(lake_fail: tuple[str, ...] = (), served: str = "2026-05-01T10:00:00") -> Accelerated:
    db = _Postgres(lambda _text: _Cursor(["latest"], [(served,)]))
    return Accelerated(_Ops("warehouse"), _Ops("lakebase", lake_fail), PostgresSql(db, TABLES), Metrics())


def test_the_serving_reads_come_from_lakebase_and_the_rest_from_the_warehouse() -> None:
    ops = _accelerated()
    assert ops.status()[0]["source"] == "lakebase"
    assert ops.alerts("orders") == [{"source": "lakebase", "read": "alerts", "args": ["orders"]}]
    assert ops.incidents()[0]["source"] == "lakebase"
    assert ops.series_index("orders")[0]["source"] == "lakebase"
    assert ops.actions("orders")[0]["source"] == "warehouse"
    assert ops.runs("orders", limit=5) == [{"source": "warehouse", "read": "runs", "args": ["orders", 5]}]
    assert ops.series("orders")[0]["source"] == "warehouse"  # forwarded
    assert ops.decide("orders", alert_id="a1", action="analysis", reason="r", author="ana") == {
        "name": "orders", "alert_id": "a1", "action": "analysis", "reason": "r", "author": "ana",
    }  # fmt: skip
    assert ops.metrics.payload()["reads"] == 4
    assert ops.metrics.payload()["fallbacks"] == 0


def test_a_lakebase_failure_is_answered_by_the_warehouse_and_counted() -> None:
    ops = _accelerated(lake_fail=("alerts",))
    assert ops.alerts("orders")[0]["source"] == "warehouse"
    assert ops.status()[0]["source"] == "lakebase"
    payload = ops.metrics.payload()
    assert payload["fallbacks"] == 1 and payload["reads"] == 1
    assert payload["last_error"] == "lakebase alerts unavailable"


def test_the_version_joins_lakebase_served_at_and_the_warehouse_probe() -> None:
    assert _accelerated().version() == "lb:2026-05-01T10:00:00|w1"
    assert _accelerated(served="2026-05-02T10:00:00").version() != _accelerated().version()


def test_the_version_falls_back_to_the_warehouse_alone() -> None:
    db = _Postgres(fail="connection refused")
    ops = Accelerated(_Ops("warehouse"), _Ops("lakebase"), PostgresSql(db, TABLES), Metrics())
    assert ops.version() == "w1"
    assert ops.metrics.payload()["fallbacks"] == 1
    assert db.executed[0][0] == 'SELECT MAX("served_at") AS "latest" FROM "sales"."stability_serving_status"'


def test_wrap_builds_the_same_operations_over_lakebase_per_user() -> None:
    opened: list[str] = []

    def opener(store: Store, user: str, credential: Any) -> _Postgres:  # noqa: ANN401, ARG001
        opened.append(user)
        return _Postgres(lambda _text: _Cursor(["dataset"], [("orders",)]))

    warehouse = Operations(SimpleNamespace(run=lambda *_: []), "main.sales", serving=True)  # pyright: ignore[reportArgumentType]
    accelerator = Accelerator(STORE, pools=Pools(STORE, opener=opener))
    wrapped = accelerator.wrap({"stability": warehouse}, "ana@example.com", str)
    accelerator.wrap({"stability": warehouse}, "ana@example.com", str)
    assert opened == ["ana@example.com"]
    ops = wrapped["stability"]
    assert isinstance(ops, Accelerated)
    assert ops.status() == [{"dataset": "orders"}]
    assert ops.warehouse is warehouse
    assert ops.lakebase.prefix == "stability_" and ops.lakebase.serving


# --- the sync after a write ----------------------------------------------------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def test_a_write_starts_the_sync_at_most_once_per_window() -> None:
    clock, calls = _Clock(), []
    accelerator = Accelerator(
        STORE, sync=lambda: calls.append(1) or [], debounce_seconds=30, clock=clock, spawn=lambda job: job()
    )
    accelerator.after_write()
    accelerator.after_write()
    clock.now += 31
    accelerator.after_write()
    assert len(calls) == 2
    payload = accelerator.snapshot()
    assert payload["syncs"] == 2 and payload["syncs_skipped"] == 1 and payload["sync_failures"] == 0


def test_a_failed_sync_is_counted_with_its_message() -> None:
    def refuse() -> list[str]:
        msg = "pipeline busy"
        raise RuntimeError(msg)

    accelerator = Accelerator(STORE, sync=refuse, spawn=lambda job: job())
    accelerator.after_write()
    accelerator2 = Accelerator(STORE, sync=lambda: ["a.b.c: missing"], spawn=lambda job: job())
    accelerator2.after_write()
    assert accelerator.snapshot()["sync_failures"] == 1 and accelerator.snapshot()["last_error"] == "pipeline busy"
    assert accelerator2.snapshot()["last_error"] == "a.b.c: missing"


def test_without_a_sync_a_write_starts_nothing() -> None:
    spawned: list[Any] = []
    accelerator = Accelerator(STORE, spawn=spawned.append)
    accelerator.after_write()
    assert spawned == []


def test_the_snapshot_names_the_store_and_never_a_credential() -> None:
    payload = Accelerator(STORE).snapshot()
    assert payload == {
        "enabled": True, "host": STORE.host, "database": STORE.database, "schema": "sales", "reads": 0,
        "fallbacks": 0, "syncs": 0, "syncs_skipped": 0, "sync_failures": 0, "last_error": "",
    }  # fmt: skip


def test_the_module_imports_no_driver_at_import_time() -> None:
    assert not hasattr(lakebase, "psycopg")

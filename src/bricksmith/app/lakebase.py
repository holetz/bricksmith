"""An optional Lakebase read accelerator for the monitoring app, independent of the Lakebase model.

The serving tables (:mod:`bricksmith.monitor.serving`) are copied to Lakebase Postgres by synced tables in snapshot
mode. The app reads them from there instead of the warehouse:

- **Store and credential.** A :class:`Store` names the host, port, database and Postgres schema. The only part that
  depends on the model is the *minter*, which returns a fresh OAuth credential used as the Postgres password:
  :func:`provisioned_minter` (database instances) or :func:`autoscaling_minter` (project endpoints).
- **Pool.** :class:`Pools` holds one ``psycopg_pool`` pool per Postgres user (bounded LRU). Its connection class mints
  a credential on every connect, and a connection lives less than the credential's hour, so no connection outlives
  its password. The user's latest minter replaces the previous one (a forwarded token is renewed by the platform).
- **Reader.** :class:`PostgresSql` implements the operations' ``Sql`` protocol over a pool. It translates the
  statements the operations already build (backtick identifiers, ``:name`` parameters) and refuses any statement that
  is not a ``SELECT`` or names a table outside the synced serving tables. Values come back as text, like the
  warehouse's.
- **Fallback.** :class:`Accelerated` answers ``status``, ``alerts``, ``incidents`` and ``series_index`` from Lakebase
  and everything else from the warehouse; a Lakebase failure answers the same read from the warehouse and is counted.
  Its data version joins Lakebase's latest ``served_at`` with the warehouse probe.
- **Sync after a write.** :class:`Accelerator` starts the snapshot sync after each write of the app, at most once per
  debounce window, in the background (decision D8 of the monitoring app's epic).

``psycopg`` and ``psycopg_pool`` (the ``postgres`` extra) are imported only where a pool is opened.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from bricksmith.clients import import_extra
from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.serving import KINDS, STATUS

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.monitor.operations import Operations

type Minter = Callable[[], str]
#: The reads answered from Lakebase; every other read and every write goes to the warehouse.
ACCELERATED = ("status", "alerts", "incidents", "series_index")
#: A Lakebase OAuth credential lives one hour; a pooled connection is closed well before.
MAX_LIFETIME = 45 * 60.0
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TABLE = re.compile(r"\bFROM\s+([A-Za-z0-9_.`]+)", re.IGNORECASE)
_FORBIDDEN = re.compile(r"\b(JOIN|INSERT|UPDATE|DELETE|MERGE|CREATE|DROP|ALTER|GRANT|UNION)\b", re.IGNORECASE)
_PARAMETER = re.compile(r"(?<![:\w]):([A-Za-z_][A-Za-z0-9_]*)")


class LakebaseError(MonitorError):
    """A statement the accelerator does not serve, or a store it cannot reach."""

    code = "lakebase"


@dataclass(frozen=True)
class Store:
    """Where the synced serving tables live: host, database, Postgres schema, port and TLS mode."""

    host: str
    database: str
    schema: str
    port: int = 5432
    sslmode: str = "require"

    def __post_init__(self) -> None:
        """Refuse a blank host or database and a schema that is not a plain name."""
        if not self.host.strip() or not self.database.strip():
            msg = "lakebase: host and database are required"
            raise LakebaseError(msg)
        if not _NAME.match(self.schema):
            msg = f"lakebase: schema must be a plain name, got {self.schema!r}"
            raise LakebaseError(msg)

    def conninfo(self, user: str) -> dict[str, Any]:
        """Return the connection parameters of ``user`` (the password is minted per connection)."""
        return {"host": self.host, "port": self.port, "dbname": self.database, "user": user, "sslmode": self.sslmode}


def provisioned_minter(client: Any, instance: str) -> Minter:  # noqa: ANN401 - a WorkspaceClient
    """Return a minter of credentials for a Lakebase Provisioned database instance, as ``client``'s identity."""

    def mint() -> str:
        found = client.database.generate_database_credential(instance_names=[instance], request_id=str(uuid.uuid4()))
        return str(found.token)

    return mint


def autoscaling_minter(client: Any, endpoint: str) -> Minter:  # noqa: ANN401 - a WorkspaceClient
    """Return a minter of credentials for a Lakebase Autoscaling endpoint (``projects/…/endpoints/…``)."""

    def mint() -> str:
        return str(client.postgres.generate_database_credential(endpoint=endpoint).token)

    return mint


class _Credential:
    """The minter of one Postgres user; replaced when a newer one arrives, read on every connect."""

    def __init__(self, mint: Minter) -> None:
        self.mint = mint

    def __call__(self) -> str:
        return self.mint()


def rotating_connection(credential: Callable[[], str]) -> type:
    """Return a ``psycopg`` connection class that sets a freshly minted password on every connect."""
    psycopg = import_extra("psycopg", "postgres")

    class RotatingConnection(psycopg.Connection):
        @classmethod
        def connect(cls, conninfo: str = "", **kwargs: Any) -> Any:  # noqa: ANN401 - a psycopg connection
            kwargs["password"] = credential()
            return super().connect(conninfo, **kwargs)

    return RotatingConnection


def open_pool(store: Store, user: str, credential: Callable[[], str], *, max_size: int = 4) -> Any:  # noqa: ANN401
    """Open a lazy pool of ``user``'s connections to ``store`` whose connections mint their own credential."""
    pool = import_extra("psycopg_pool", "postgres")
    return pool.ConnectionPool(
        kwargs={**store.conninfo(user), "prepare_threshold": None},
        connection_class=rotating_connection(credential),
        min_size=0,
        max_size=max_size,
        max_lifetime=MAX_LIFETIME,
        timeout=10.0,
        open=True,
        name=f"lakebase-{user}",
    )


class Pools:
    """One pool per Postgres user, at most ``max_users`` (the least recently used is closed)."""

    def __init__(
        self,
        store: Store,
        *,
        max_users: int = 32,
        opener: Callable[[Store, str, Callable[[], str]], Any] = open_pool,
    ) -> None:
        """Bind the store, the user cap and the opener (injectable for tests)."""
        self.store, self.max_users, self._opener = store, max(1, max_users), opener
        self._pools: OrderedDict[str, tuple[Any, _Credential]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, user: str, mint: Minter) -> Any:  # noqa: ANN401 - a ConnectionPool
        """Return ``user``'s pool, opened on first use; ``mint`` becomes the user's minter from now on."""
        if not user:
            msg = "lakebase: a Postgres user is required"
            raise LakebaseError(msg)
        closing: list[Any] = []
        with self._lock:
            held = self._pools.get(user)
            if held is None:
                credential = _Credential(mint)
                held = (self._opener(self.store, user, credential), credential)
                self._pools[user] = held
                while len(self._pools) > self.max_users:
                    closing.append(self._pools.popitem(last=False)[1][0])
            else:
                held[1].mint = mint
            self._pools.move_to_end(user)
        for pool in closing:
            pool.close()
        return held[0]

    def close(self) -> None:
        """Close every pool."""
        with self._lock:
            pools = [pool for pool, _ in self._pools.values()]
            self._pools.clear()
        for pool in pools:
            pool.close()


def _text(value: object) -> object:
    """Render a Postgres value as the warehouse renders it: text, ``true``/``false``, ISO dates; ``None`` kept."""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime | date):
        return value.isoformat()
    return str(value)


def translate(statement: str, tables: Mapping[str, str]) -> str:
    """Return ``statement`` in Postgres form, or refuse one the accelerator does not serve.

    ``tables`` maps each served table's warehouse name to its Postgres name. Only a single-table ``SELECT`` over those
    tables is served: backticks become double quotes and ``:name`` becomes ``%(name)s``.
    """
    text = statement.strip()
    if not text.upper().startswith("SELECT ") or ";" in text or _FORBIDDEN.search(text):
        msg = f"lakebase: only a single-table SELECT is served, got {text[:80]!r}"
        raise LakebaseError(msg)
    names = _TABLE.findall(text)
    if len(names) != 1 or names[0] not in tables:
        msg = f"lakebase: {', '.join(names) or 'no table'} is not a synced serving table"
        raise LakebaseError(msg)
    text = _TABLE.sub(lambda m: f"FROM {tables[m.group(1)]}", text)
    return _PARAMETER.sub(r"%(\1)s", text.replace("%", "%%").replace("`", '"'))


class PostgresSql:
    """The operations' ``Sql`` over a Lakebase pool, restricted to the synced serving tables."""

    def __init__(self, pool: Any, tables: Mapping[str, str]) -> None:  # noqa: ANN401 - a ConnectionPool
        """Bind the pool and the map of served tables (warehouse name to Postgres name)."""
        self.pool, self.tables = pool, dict(tables)

    def run(self, statement: str, params: Mapping[str, object] | None = None) -> list[dict[str, Any]]:
        """Run a served read and return its rows with text values."""
        text = translate(statement, self.tables)
        with self.pool.connection() as connection:
            cursor = connection.execute(text, dict(params or {}))
            columns = [c.name for c in cursor.description or ()]
            return [{c: _text(v) for c, v in zip(columns, row, strict=True)} for row in cursor.fetchall()]


def served_tables(scope: str, prefix: str, schema: str) -> dict[str, str]:
    """Return the map of the serving tables of one monitor: ``scope.prefix<kind>`` to ``"schema"."prefix<kind>"``."""
    if not _NAME.match(schema) or not re.match(r"^[A-Za-z0-9_]*$", prefix):
        msg = f"lakebase: schema and prefix must be plain names, got {schema!r} {prefix!r}"
        raise LakebaseError(msg)
    return {f"{scope}.{prefix}{kind}": f'"{schema}"."{prefix}{kind}"' for kind in KINDS}


@dataclass
class Metrics:
    """What the accelerator did: reads served, fallbacks to the warehouse, syncs started, skipped and failed."""

    reads: int = 0
    fallbacks: int = 0
    syncs: int = 0
    syncs_skipped: int = 0
    sync_failures: int = 0
    last_error: str = ""
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def count(self, name: str, error: BaseException | str | None = None) -> None:
        """Add one to the counter ``name`` and keep the type of the error, or the text given for it, if any."""
        with self._lock:
            setattr(self, name, getattr(self, name) + 1)
            if error is not None:
                self.last_error = (error if isinstance(error, str) else type(error).__name__)[:500]

    def payload(self) -> dict[str, Any]:
        """Return the counters."""
        with self._lock:
            names = ("reads", "fallbacks", "syncs", "syncs_skipped", "sync_failures", "last_error")
            return {name: getattr(self, name) for name in names}


class Accelerated:
    """One monitor's operations with the serving reads answered from Lakebase, falling back to the warehouse."""

    def __init__(self, warehouse: Operations, lakebase: Any, sql: PostgresSql, metrics: Metrics) -> None:  # noqa: ANN401
        """Bind the warehouse operations, the same operations over Lakebase, its runner and the shared metrics."""
        self.warehouse, self.lakebase, self.sql, self.metrics = warehouse, lakebase, sql, metrics

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401 - every other read and write is the warehouse's
        """Forward every other attribute (series, marks, mark, reprocess, replay…) to the warehouse operations."""
        return getattr(self.warehouse, name)

    def _served(self, read: str, *args: Any) -> Any:  # noqa: ANN401 - the read's rows
        try:
            rows = getattr(self.lakebase, read)(*args)
        except Exception as error:  # noqa: BLE001 - any Lakebase failure is answered by the warehouse
            self.metrics.count("fallbacks", error)
            return getattr(self.warehouse, read)(*args)
        self.metrics.count("reads")
        return rows

    def status(self) -> list[dict[str, Any]]:
        """Return the status rows from Lakebase, or from the warehouse when Lakebase fails."""
        return self._served("status")

    def alerts(self, name: str | None = None, /) -> list[dict[str, Any]]:
        """Return the open alerts from Lakebase, or from the warehouse when Lakebase fails."""
        return self._served("alerts", name)

    def incidents(self, name: str | None = None, /) -> list[dict[str, Any]]:
        """Return the incidents from Lakebase, or from the warehouse when Lakebase fails."""
        return self._served("incidents", name)

    def series_index(self, name: str | None = None, /) -> list[dict[str, Any]]:
        """Return the series index from Lakebase, or from the warehouse when Lakebase fails."""
        return self._served("series_index", name)

    def read_series_index(self, name: str | None = None, /) -> Any:  # noqa: ANN401 - a ListRead
        """Return the series index and whether it goes on, from Lakebase or from the warehouse when Lakebase fails."""
        return self._served("read_series_index", name)

    def actions(self, name: str | None = None, /) -> list[dict[str, Any]]:
        """Return the action history from the warehouse (the system of record)."""
        return self.warehouse.actions(name)

    def runs(self, name: str | None = None, /, limit: int = 20) -> list[dict[str, Any]]:
        """Return the latest runs from the warehouse."""
        return self.warehouse.runs(name, limit=limit)

    def decide(self, name: str, /, *, alert_id: str, action: str, reason: str, author: str, **extra: str) -> dict:
        """Append a decision through the warehouse."""
        return self.warehouse.decide(name, alert_id=alert_id, action=action, reason=reason, author=author, **extra)

    def version(self) -> str:
        """Return Lakebase's latest ``served_at`` joined with the warehouse version (alone when Lakebase fails)."""
        probe = getattr(self.warehouse, "version", None)
        base = str(probe()) if callable(probe) else ""
        status = next(name for name in self.sql.tables if name.endswith(STATUS))
        try:
            statement = f"SELECT MAX(`served_at`) AS `latest` FROM {status}"  # noqa: S608 - a served table name
            rows = self.sql.run(statement, {})
        except Exception as error:  # noqa: BLE001 - the warehouse version still keys the cache
            self.metrics.count("fallbacks", error)
            return base
        return f"lb:{(rows[0].get('latest') or '') if rows else ''}|{base}"


def _spawn(job: Callable[[], None]) -> None:
    threading.Thread(target=job, daemon=True).start()


class Accelerator:
    """Wrap a caller's monitors with Lakebase reads and start the snapshot sync after the app's writes."""

    def __init__(  # noqa: PLR0913 - the store, its pools, the sync and one keyword per tunable
        self,
        store: Store,
        *,
        pools: Pools | None = None,
        sync: Callable[[], list[str]] | None = None,
        debounce_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
        spawn: Callable[[Callable[[], None]], None] = _spawn,
    ) -> None:
        """Bind the store, the pools, the sync (``None``: no sync after writes) and the debounce window."""
        self.store, self.pools = store, pools or Pools(store)
        self._sync, self.debounce_seconds, self._clock, self._spawn = sync, debounce_seconds, clock, spawn
        self._last_sync: float | None = None
        self._lock = threading.Lock()
        self.metrics = Metrics()

    def wrap(self, monitors: Mapping[str, Operations], user: str, mint: Minter) -> dict[str, Operations]:
        """Return ``monitors`` with their serving reads answered from Lakebase as ``user``."""
        pool = self.pools.get(user, mint)
        wrapped: dict[str, Operations] = {}
        for kind, ops in monitors.items():
            scope, prefix = getattr(ops, "scope", ""), getattr(ops, "prefix", "")
            sql = PostgresSql(pool, served_tables(scope, prefix, self.store.schema))
            lakebase = type(ops)(sql, scope, prefix=prefix, serving=True)  # pyright: ignore[reportCallIssue]
            wrapped[kind] = Accelerated(ops, lakebase, sql, self.metrics)  # pyright: ignore[reportArgumentType]
        return wrapped

    def after_write(self) -> None:
        """Start the snapshot sync in the background, unless one started within the debounce window."""
        if self._sync is None:
            return
        now = self._clock()
        with self._lock:
            if self._last_sync is not None and now - self._last_sync < self.debounce_seconds:
                self.metrics.count("syncs_skipped")
                return
            self._last_sync = now
        self._spawn(self._run_sync)

    def _run_sync(self) -> None:
        assert self._sync is not None  # noqa: S101 - after_write checked; narrows the type
        try:
            failed = self._sync()
        except Exception as error:  # noqa: BLE001 - a sync is best effort
            failed = [type(error).__name__]
        if failed:
            self.metrics.count("sync_failures", "; ".join(failed))
        else:
            self.metrics.count("syncs")

    def snapshot(self) -> dict[str, Any]:
        """Return the store and the counters, for the app's ``/api/lakebase`` route."""
        where = {"host": self.store.host, "database": self.store.database, "schema": self.store.schema}
        return {"enabled": True, **where, **self.metrics.payload()}


__all__ = [
    "ACCELERATED",
    "MAX_LIFETIME",
    "Accelerated",
    "Accelerator",
    "LakebaseError",
    "Metrics",
    "Minter",
    "Pools",
    "PostgresSql",
    "Store",
    "autoscaling_minter",
    "open_pool",
    "provisioned_minter",
    "rotating_connection",
    "served_tables",
    "translate",
]

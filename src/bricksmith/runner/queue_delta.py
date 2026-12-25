"""The durable task queue in a Delta table, shared by worker processes on any machine that reaches it.

:class:`DeltaQueueStore` implements :class:`bricksmith.runner.queue.QueueStore` with SQL statements and named parameters
only, over any runner with ``run(statement, params) -> rows`` (the monitoring ``SqlRunner`` on a warehouse fits, and
:class:`SparkStatements` adapts a Spark session whose catalog has Delta). Each update is a conditional ``UPDATE``: Delta
commits concurrent writers optimistically, so of two workers claiming the same row one commit fails with a concurrency
conflict or matches nothing; the store retries a conflicting update a bounded number of times and the worker's
read-back of its fencing token decides who owns the row. Freezing is a ``MERGE`` that inserts only the missing rows.
An operator mark is an ``UPDATE`` guarded by the row's state and ``updated`` stamp as read. A table created before the
``origin``, ``opened``, ``reclaims``, ``suspect`` or ``revision`` columns gets them from
:meth:`DeltaQueueStore.ensure`; a null in one of them reads as its default.
"""

from __future__ import annotations

import json
import random
import re
import time
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.errors import ConfigError
from bricksmith.runner.queue import (
    CLAIMED,
    PENDING,
    QUEUE,
    SUSPECT,
    SUSPECT_RECLAIMS,
    QueueConflictError,
    QueueRow,
    markable_changes,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

#: The queue table's columns and their SQL types, in order.
COLUMNS = (
    ("run_id", "STRING"),
    ("task_id", "STRING"),
    ("position", "INT"),
    ("priority", "DOUBLE"),
    ("depends_on", "STRING"),
    ("plan_fingerprint", "STRING"),
    ("state", "STRING"),
    ("owner", "STRING"),
    ("token", "STRING"),
    ("lease_until", "DOUBLE"),
    ("claims", "INT"),
    ("result", "STRING"),
    ("updated", "DOUBLE"),
    ("origin", "STRING"),
    ("opened", "DOUBLE"),
    ("reclaims", "INT"),
    ("suspect", "BOOLEAN"),
    ("revision", "STRING"),
)
#: The SQL type each markable field is cast to; the rest are strings.
_CASTS = {"lease_until": "DOUBLE", "claims": "INT", "reclaims": "INT", "suspect": "BOOLEAN"}
_IDENT = r"`?[A-Za-z_][A-Za-z0-9_]*`?"
_TABLE = re.compile(rf"^{_IDENT}\.{_IDENT}\.{_IDENT}$")
_PATH = re.compile(r"^delta\.`/[^`\s]+`$")
#: Java packages have ``concurrent`` in their names: ``java.util.concurrent.ExecutionException`` is no conflict.
_CONFLICT = re.compile(r"(?!(?<=\.)concurrent\.)concurrent|conflict", re.IGNORECASE)
#: One line of a Java stack trace. Spark's thread pool is in the trace of every failed job, whatever its cause.
_FRAME = re.compile(r"^\s*at\s.*$", re.MULTILINE)
#: The longest random wait between two tries of a conflicting update, in seconds; without it the doubling reaches days.
_LONGEST_BACKOFF = 10.0


class Statements(Protocol):
    """Anything that runs one statement with named parameters and returns its rows as mappings."""

    def run(self, statement: str, params: Mapping[str, object] | None = None) -> Sequence[Mapping[str, Any]]:
        """Execute ``statement`` with ``params``; return its rows."""
        ...


class SparkStatements:
    """Run statements on a Spark session (its catalog must have Delta) with named parameters."""

    def __init__(self, spark: Any) -> None:  # noqa: ANN401 - a SparkSession, untyped here
        """Bind the session."""
        self.spark = spark

    def run(self, statement: str, params: Mapping[str, object] | None = None) -> list[dict[str, Any]]:
        """Execute ``statement`` with ``params``; return its rows as dictionaries."""
        return [row.asDict() for row in self.spark.sql(statement, args=dict(params or {})).collect()]


def _conflict(error: BaseException) -> bool:
    """Tell whether Delta refused the update for a concurrent one, from the error's own words, not its stack trace."""
    return bool(_CONFLICT.search(_FRAME.sub("", f"{type(error).__name__} {error}")))


class DeltaQueueStore:
    """The queue rows in the Delta table ``catalog.schema.table`` or ``delta.`/absolute/path```."""

    def __init__(
        self,
        sql: Statements,
        table: str,
        *,
        retries: int = 20,
        backoff: float = 0.2,
        wait: Callable[[float], None] = time.sleep,
    ) -> None:
        """Bind the runner and the table; a name that is neither form is refused.

        A conflicting update is retried up to ``retries`` times after a random wait of up to ``backoff`` seconds
        (doubling, never above 10 seconds); then it raises
        :class:`~bricksmith.runner.queue.QueueConflictError`. Any other error is raised at once.
        """
        name = table.strip()
        if not (_TABLE.match(name) or _PATH.match(name)):
            msg = f"queue table must be catalog.schema.table or delta.`/absolute/path`, got {table!r}"
            raise ConfigError(msg)
        self.sql, self.table = sql, name
        self._retries, self._backoff, self._wait = retries, backoff, wait

    def _run(self, statement: str, params: Mapping[str, object]) -> Sequence[Mapping[str, Any]]:
        delay = self._backoff
        for attempt in range(self._retries + 1):
            try:
                return self.sql.run(statement, params)
            except Exception as error:
                if not _conflict(error):
                    raise
                if attempt == self._retries:
                    msg = f"queue table {self.table}: update kept conflicting with concurrent writers"
                    raise QueueConflictError(msg) from error
                self._wait(random.uniform(0, delay))  # noqa: S311 - jitter, not security
                delay = min(delay * 2, max(self._backoff, _LONGEST_BACKOFF))
        return ()  # pragma: no cover - the loop returns or raises

    def ensure(self) -> None:
        """Create the table when it does not exist, and add the columns a table created by an older version lacks."""
        columns = ", ".join(f"{name} {kind}" for name, kind in COLUMNS)
        self._run(f"CREATE TABLE IF NOT EXISTS {self.table} ({columns}) USING delta", {})
        found = {str(r.get("col_name", "")).strip() for r in self._run(f"DESCRIBE TABLE {self.table}", {})}
        missing = [f"{name} {kind}" for name, kind in COLUMNS if name not in found]
        if missing:
            self._run(f"ALTER TABLE {self.table} ADD COLUMNS ({', '.join(missing)})", {})

    def insert(self, rows: Sequence[QueueRow]) -> None:
        """Insert the rows whose ``(run_id, task_id)`` is not in the table yet."""
        if not rows:
            return
        schema = ", ".join(f"{name}: {kind}" for name, kind in COLUMNS)
        statement = (
            f"MERGE INTO {self.table} AS q "
            f"USING (SELECT inline(from_json(:rows, 'array<struct<{schema}>>'))) AS s "
            "ON q.run_id = s.run_id AND q.task_id = s.task_id WHEN NOT MATCHED THEN INSERT *"
        )
        self._run(statement, {"rows": json.dumps([_values(r) for r in rows])})

    def rows(self, run_id: str) -> list[QueueRow]:
        """Return the run's rows in plan position order."""
        found = self._run(f"SELECT * FROM {self.table} WHERE run_id = :run_id ORDER BY position", {"run_id": run_id})  # noqa: S608
        return [_row(r) for r in found]

    def _update(self, row: QueueRow, sets: str, where: str, params: Mapping[str, object]) -> None:
        statement = (
            f"UPDATE {self.table} SET {sets}, updated = CAST(:now AS DOUBLE) "  # noqa: S608 - validated name
            f"WHERE run_id = :run_id AND task_id = :task_id AND ({where})"
        )
        self._run(statement, {"run_id": row.run_id, "task_id": row.task_id, **params})

    def claim(self, row: QueueRow, *, now: float, owner: str, fence: str, lease_until: float) -> None:
        """Claim the row when it is pending or suspect, or claimed under an expired lease it may take over.

        Taking over an expired claim counts one more ``reclaims``; a suspect, or a claim whose takeover would be the
        :data:`~bricksmith.runner.queue.SUSPECT_RECLAIMS`-th, is not taken over.
        """
        self._update(
            row,
            f"reclaims = coalesce(reclaims, 0) + CASE WHEN state = '{CLAIMED}' THEN 1 ELSE 0 END, "
            f"state = '{CLAIMED}', owner = :owner, token = :fence, lease_until = CAST(:lease_until AS DOUBLE), "
            "claims = claims + 1",
            f"state IN ('{PENDING}', '{SUSPECT}') OR (state = '{CLAIMED}' AND lease_until < CAST(:now AS DOUBLE) "
            "AND NOT coalesce(suspect, false) AND coalesce(reclaims, 0) + 1 < CAST(:reclaims AS INT))",
            {"now": now, "owner": owner, "fence": fence, "lease_until": lease_until, "reclaims": SUSPECT_RECLAIMS},
        )

    def renew(self, row: QueueRow, *, fence: str, lease_until: float, now: float) -> None:
        """Extend the lease held under ``fence``."""
        self._update(
            row, "lease_until = CAST(:lease_until AS DOUBLE)", f"state = '{CLAIMED}' AND token = :fence",
            {"now": now, "fence": fence, "lease_until": lease_until},
        )  # fmt: skip

    def finish(self, row: QueueRow, *, fence: str, state: str, result: str, now: float) -> None:
        """Store the final state of a claim held under ``fence``."""
        self._update(
            row, "state = :state, result = :result", f"state = '{CLAIMED}' AND token = :fence",
            {"now": now, "fence": fence, "state": state, "result": result},
        )  # fmt: skip

    def settle(self, row: QueueRow, *, state: str, result: str, now: float) -> None:
        """Store a final state on a pending row."""
        self._update(
            row,
            "state = :state, result = :result",
            f"state = '{PENDING}'",
            {"now": now, "state": state, "result": result},
        )

    def mark(self, row: QueueRow, *, changes: Mapping[str, object], now: float) -> None:
        """Apply ``changes`` when the row's state and ``updated`` are still ``row``'s."""
        fields = markable_changes(changes)
        if not fields:
            return
        sets = ", ".join(
            f"{name} = CAST(:set_{name} AS {_CASTS[name]})" if name in _CASTS else f"{name} = :set_{name}"
            for name in sorted(fields)
        )
        params = {f"set_{name}": value for name, value in fields.items()}
        where = "state = :read_state AND updated = CAST(:read_updated AS DOUBLE)"
        self._update(row, sets, where, {"now": now, "read_state": row.state, "read_updated": row.updated, **params})


def _values(row: QueueRow) -> dict[str, object]:
    return {
        "run_id": row.run_id, "task_id": row.task_id, "position": row.position, "priority": row.priority,
        "depends_on": json.dumps(list(row.depends_on)), "plan_fingerprint": row.plan_fingerprint, "state": row.state,
        "owner": row.owner, "token": row.token, "lease_until": row.lease_until, "claims": row.claims,
        "result": row.result, "updated": row.updated, "origin": row.origin, "opened": row.opened,
        "reclaims": row.reclaims, "suspect": row.suspect, "revision": row.revision,
    }  # fmt: skip


def _row(data: Mapping[str, Any]) -> QueueRow:
    return QueueRow(
        run_id=str(data["run_id"]),
        task_id=str(data["task_id"]),
        position=int(data["position"]),
        priority=float(data["priority"] or 0.0),
        depends_on=tuple(json.loads(data["depends_on"] or "[]")),
        plan_fingerprint=str(data["plan_fingerprint"]),
        state=str(data["state"]),
        owner=str(data["owner"] or ""),
        token=str(data["token"] or ""),
        lease_until=float(data["lease_until"] or 0.0),
        claims=int(data["claims"] or 0),
        result=str(data["result"] or ""),
        updated=float(data["updated"] or 0.0),
        origin=str(data.get("origin") or QUEUE),
        opened=float(data.get("opened") or 0.0),
        reclaims=int(data.get("reclaims") or 0),
        suspect=_flag(data.get("suspect")),
        revision=str(data.get("revision") or ""),
    )


def _flag(value: object) -> bool:
    """Read a boolean column; a runner that answers in text (a SQL warehouse) gives ``"true"`` or ``"false"``."""
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return bool(value)


__all__ = ["COLUMNS", "DeltaQueueStore", "SparkStatements", "Statements"]

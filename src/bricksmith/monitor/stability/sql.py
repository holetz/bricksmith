"""Run SQL on a declared warehouse through the Statement Execution API, with named parameters only.

The operations layer never builds statement text from values: a value travels as a named parameter (``:name``) and only
validated table names are part of the text. :class:`SqlRunner` wraps a workspace client (built from one explicit
profile through :mod:`bricksmith.clients`) and returns rows as dictionaries: every row of the result, or an error. The
API splits a larger result into chunks; they are read in order, and a result that cannot be read whole is refused.
"""

from __future__ import annotations

import contextlib
import re
import time
from typing import TYPE_CHECKING, Any

from bricksmith.clients import import_extra
from bricksmith.monitor.errors import MonitorError, StatementError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

#: Terminal states of a statement other than success.
_FAILED = ("FAILED", "CANCELED", "CLOSED")
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
type Parameters = Mapping[str, object]


def _state(response: Any) -> str:  # noqa: ANN401 - an SDK response
    state = response.status.state
    return str(getattr(state, "value", state))


def _sdk_parameter(name: str, value: str | None) -> Any:  # noqa: ANN401 - an SDK object
    sql = import_extra("databricks.sdk.service.sql", "sdk")
    return sql.StatementParameterListItem(name=name, value=value, type="STRING")


class SqlRunner:
    """Execute statements on one warehouse; ``parameter`` builds one named parameter (injectable for tests)."""

    def __init__(  # noqa: PLR0913 - the statement bounds are keyword-only knobs
        self,
        workspace: Any,  # noqa: ANN401 - a WorkspaceClient or a fake
        warehouse_id: str,
        *,
        parameter: Callable[[str, str | None], Any] = _sdk_parameter,
        poll_seconds: float = 1.0,
        max_polls: int = 600,
        timeout_seconds: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Bind the workspace client and the warehouse; a blank warehouse id is refused.

        ``timeout_seconds`` bounds one statement and the reading of its result: past it the statement is cancelled and
        the call raises; ``None`` keeps the polling limit as the only bound. ``clock`` is the deadline's monotonic
        clock (a test's override).
        """
        if not warehouse_id.strip():
            msg = "stability operations need a warehouse id (--warehouse)"
            raise MonitorError(msg)
        self.workspace = workspace
        self.warehouse_id = warehouse_id
        self._parameter = parameter
        self._poll = poll_seconds
        self._max_polls = max_polls
        self._timeout = timeout_seconds
        self._clock = clock

    def _first_wait(self) -> str:
        """Return the first ``wait_timeout``: 30 s, capped by the timeout and never below the API's 5 s minimum."""
        if self._timeout is None:
            return "30s"
        return f"{max(5, min(30, int(self._timeout)))}s"

    def _check_deadline(self, statement_id: str, started: float) -> None:
        """Cancel the statement and raise once ``timeout_seconds`` have passed since ``started``."""
        if self._timeout is None or self._clock() - started < self._timeout:
            return
        with contextlib.suppress(Exception):
            self.workspace.statement_execution.cancel_execution(statement_id)
        msg = f"stability sql: statement {statement_id} timed out after {self._timeout:g} s and was cancelled"
        raise MonitorError(msg)

    def run(self, statement: str, params: Parameters | None = None) -> list[dict[str, Any]]:
        """Execute ``statement`` with named ``params``; return all its rows (empty for a write).

        A result the API truncated, or one with a chunk that cannot be read, raises: a part never passes for the whole.
        """
        items = [self._parameter(_checked(k), None if v is None else str(v)) for k, v in (params or {}).items()]
        api = self.workspace.statement_execution
        started = self._clock()
        response = api.execute_statement(
            statement=statement, warehouse_id=self.warehouse_id, parameters=items, wait_timeout=self._first_wait()
        )
        polls = 0
        while _state(response) in ("PENDING", "RUNNING"):
            self._check_deadline(response.statement_id, started)
            polls += 1
            if polls > self._max_polls:
                msg = f"stability sql: statement {response.statement_id} did not finish"
                raise MonitorError(msg)
            time.sleep(self._poll)
            response = api.get_statement(response.statement_id)
        state = _state(response)
        if state in _FAILED or state != "SUCCEEDED":
            error = getattr(response.status, "error", None)
            msg = f"stability sql: statement {state.lower()}: {getattr(error, 'message', '') or 'no message'}"
            raise StatementError(msg)
        columns = _columns(response)
        return [dict(zip(columns, row, strict=False)) for row in self._data(response, started)]

    def _data(self, response: Any, started: float) -> list[Any]:  # noqa: ANN401 - an SDK response
        """Return the values of every chunk in order; refuse a truncated result or one with a part missing."""
        manifest, chunk = getattr(response, "manifest", None), getattr(response, "result", None)
        name = f"stability sql: statement {response.statement_id}"
        if getattr(manifest, "truncated", None):
            msg = f"{name} returned more than one read holds; nothing is shown"
            raise MonitorError(msg)
        rows = list(getattr(chunk, "data_array", None) or [])
        chunks, position = 1, 0
        while (following := getattr(chunk, "next_chunk_index", None)) is not None:
            if following <= position:
                msg = f"{name} names chunk {following} after chunk {position}; its result is refused"
                raise MonitorError(msg)
            position = following
            self._check_deadline(response.statement_id, started)
            try:
                chunk = self.workspace.statement_execution.get_statement_result_chunk_n(response.statement_id, position)
            except Exception as error:
                # The type only: callers read "not found" in a message as a table that does not exist yet.
                msg = f"{name}: chunk {position} of its result could not be read ({type(error).__name__})"
                raise MonitorError(msg) from error
            self._check_deadline(response.statement_id, started)  # a slow last chunk has no next one to check before
            rows.extend(getattr(chunk, "data_array", None) or [])
            chunks += 1
        for what, read, total in (
            ("chunks", chunks, getattr(manifest, "total_chunk_count", None)),
            ("rows", len(rows), getattr(manifest, "total_row_count", None)),
        ):
            if total is not None and read < total:
                msg = f"{name} returned {read} of {total} {what}; its result is refused"
                raise MonitorError(msg)
        return rows


def _checked(name: str) -> str:
    if not _NAME.match(name):
        msg = f"stability sql: parameter name {name!r} is not a plain name"
        raise MonitorError(msg)
    return name


def _columns(response: Any) -> list[str]:  # noqa: ANN401 - an SDK response
    manifest = getattr(response, "manifest", None)
    return [c.name for c in manifest.schema.columns] if manifest is not None and manifest.schema else []


def write_row(table: str, row: Mapping[str, Any], columns: Sequence[str]) -> tuple[str, dict[str, object]]:
    """Return the ``INSERT`` text and the named parameters that append ``row`` to ``table``.

    ``table`` must already be a validated name (``tables.table_name``); every value, ``valid_until`` included (cast to
    ``DATE``), is a parameter, so nothing in ``row`` can alter the statement.
    """
    marks = ", ".join(f"CAST(:{c} AS DATE)" if c == "valid_until" else f":{c}" for c in columns)
    statement = f"INSERT INTO {table} ({', '.join(f'`{c}`' for c in columns)}) VALUES ({marks})"  # noqa: S608
    return statement, {c: (row.get(c) or None) if c == "valid_until" else row.get(c) for c in columns}


__all__ = ["Parameters", "SqlRunner", "write_row"]

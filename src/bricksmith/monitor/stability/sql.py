"""Run SQL on a declared warehouse through the Statement Execution API, with named parameters only.

The operations layer never builds statement text from values: a value travels as a named parameter (``:name``) and only
validated table names are part of the text. :class:`SqlRunner` wraps a workspace client (built from one explicit
profile through :mod:`bricksmith.clients`) and returns rows as dictionaries.
"""

from __future__ import annotations

import contextlib
import re
import time
from typing import TYPE_CHECKING, Any

from bricksmith.clients import import_extra
from bricksmith.monitor.errors import MonitorError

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
        whole: bool = False,
    ) -> None:
        """Bind the workspace client and the warehouse; a blank warehouse id is refused.

        ``timeout_seconds`` bounds one statement: past it the statement is cancelled and the call raises; ``None``
        keeps the polling limit as the only bound. ``clock`` is the deadline's monotonic clock (a test's override).
        Only the first chunk of a result is read; with ``whole`` a result the API says is cut (truncated, or in more
        than one chunk) raises instead of passing for all of it.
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
        self._whole = whole

    def _first_wait(self) -> str:
        """Return the first ``wait_timeout``: 30 s, capped by the timeout and never below the API's 5 s minimum."""
        if self._timeout is None:
            return "30s"
        return f"{max(5, min(30, int(self._timeout)))}s"

    def run(self, statement: str, params: Parameters | None = None) -> list[dict[str, Any]]:
        """Execute ``statement`` with named ``params``; return its rows (empty for a write)."""
        items = [self._parameter(_checked(k), None if v is None else str(v)) for k, v in (params or {}).items()]
        api = self.workspace.statement_execution
        started = self._clock()
        response = api.execute_statement(
            statement=statement, warehouse_id=self.warehouse_id, parameters=items, wait_timeout=self._first_wait()
        )
        polls = 0
        while _state(response) in ("PENDING", "RUNNING"):
            if self._timeout is not None and self._clock() - started >= self._timeout:
                with contextlib.suppress(Exception):
                    api.cancel_execution(response.statement_id)
                msg = (
                    f"stability sql: statement {response.statement_id} timed out after "
                    f"{self._timeout:g} s and was cancelled"
                )
                raise MonitorError(msg)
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
            raise MonitorError(msg)
        if self._whole and _cut(response):
            msg = (
                f"stability sql: statement {response.statement_id} returned more than one read holds; nothing is shown"
            )
            raise MonitorError(msg)
        return _rows(response)


def _checked(name: str) -> str:
    if not _NAME.match(name):
        msg = f"stability sql: parameter name {name!r} is not a plain name"
        raise MonitorError(msg)
    return name


def _cut(response: Any) -> bool:  # noqa: ANN401 - an SDK response
    """Tell whether the first chunk is not the whole result, by the manifest's and the chunk's own fields."""
    manifest, result = getattr(response, "manifest", None), getattr(response, "result", None)
    return (
        bool(getattr(manifest, "truncated", False))
        or (getattr(manifest, "total_chunk_count", None) or 0) > 1
        or getattr(result, "next_chunk_index", None) is not None
    )


def _rows(response: Any) -> list[dict[str, Any]]:  # noqa: ANN401 - an SDK response
    result = getattr(response, "result", None)
    data = getattr(result, "data_array", None) or []
    manifest = getattr(response, "manifest", None)
    columns = [c.name for c in manifest.schema.columns] if manifest is not None and manifest.schema else []
    return [dict(zip(columns, row, strict=False)) for row in data]


def write_row(table: str, row: Mapping[str, Any], columns: Sequence[str]) -> tuple[str, dict[str, object]]:
    """Return the ``INSERT`` text and the named parameters that append ``row`` to ``table``.

    ``table`` must already be a validated name (``tables.table_name``); every value, ``valid_until`` included (cast to
    ``DATE``), is a parameter, so nothing in ``row`` can alter the statement.
    """
    marks = ", ".join(f"CAST(:{c} AS DATE)" if c == "valid_until" else f":{c}" for c in columns)
    statement = f"INSERT INTO {table} ({', '.join(f'`{c}`' for c in columns)}) VALUES ({marks})"  # noqa: S608
    return statement, {c: (row.get(c) or None) if c == "valid_until" else row.get(c) for c in columns}


__all__ = ["Parameters", "SqlRunner", "write_row"]

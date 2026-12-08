"""Workspace tools of the MCP server: run diagnosis, table freshness and the guarded read-only query.

The workspace client is built on first use from one explicit context (the ``sdk``/``mcp`` extra); the server never
stores a credential, only the profile name the SDK authenticates with. Statements run on a declared SQL warehouse
through :class:`~bricksmith.monitor.stability.sql.SqlRunner` and are bounded by a timeout.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ValidationError
from bricksmith.mcp.scope import plain_table
from bricksmith.mcp.sqlguard import MAX_ROWS, guard_select, wrap
from bricksmith.mcp.tools import Tool

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.mcp.scope import Scope
    from bricksmith.mcp.tools import Arguments

type Runner = Callable[[str], list[dict[str, Any]]]

STATEMENT_TIMEOUT_SECONDS = 120.0
HISTORY_ROWS = 100


def _sql_runner(client: Any, warehouse: str) -> Runner:  # noqa: ANN401 - a WorkspaceClient or a fake
    from bricksmith.monitor.stability.sql import SqlRunner  # noqa: PLC0415 - loaded with the first statement

    return SqlRunner(client, warehouse, timeout_seconds=STATEMENT_TIMEOUT_SECONDS).run


class Workspace:
    """A lazily built workspace client plus the warehouse the statements run on."""

    def __init__(
        self,
        client: Callable[[], Any],
        warehouse: str | None,
        *,
        runner: Callable[[Any, str], Runner] = _sql_runner,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        scope: Scope | None = None,
    ) -> None:
        """Keep the client factory and the execution slice; nothing connects until a tool needs the workspace."""
        self._factory = client
        self._client: Any = None
        self._warehouse = (warehouse or "").strip() or None
        self._runner = runner
        self._clock = clock
        self.scope = scope

    def client(self) -> Any:  # noqa: ANN401 - a WorkspaceClient or a fake
        """Return the workspace client, built once."""
        if self._client is None:
            self._client = self._factory()
        return self._client

    def run(self, statement: str) -> list[dict[str, Any]]:
        """Run one statement on the warehouse; refused when no warehouse is configured."""
        if self._warehouse is None:
            msg = "this tool needs a SQL warehouse: start the server with --warehouse ID (or BRICKSMITH_WAREHOUSE_ID)"
            raise ValidationError(msg)
        try:
            return self._runner(self.client(), self._warehouse)(statement)
        except ValidationError as error:
            raise ValidationError(error.message.removeprefix("stability sql: ")) from None

    def run_diagnosis(self, arguments: Arguments) -> dict[str, Any]:
        """Diagnose one job or task run from its id."""
        from bricksmith.ops.runs import diagnose_run  # noqa: PLC0415 - loaded where used

        return diagnose_run(self.client(), arguments["run_id"]).to_dict()

    def table_freshness(self, arguments: Arguments) -> dict[str, Any]:
        """Return the last data change of a Delta table and, with ``max_age_seconds``, the freshness verdict."""
        from bricksmith.ops.inspect_spark import _NON_DATA_PREFIXES  # noqa: PLC0415 - loaded where used
        from bricksmith.ops.readiness import TableStats, evaluate_freshness  # noqa: PLC0415
        from bricksmith.storage.sql import quote  # noqa: PLC0415

        name = plain_table(arguments["table"])
        history = (
            f"SELECT operation, CAST(unix_timestamp(timestamp) AS BIGINT) AS epoch, version "  # noqa: S608 - validated
            f"FROM (DESCRIBE HISTORY {quote(name)}) ORDER BY version DESC LIMIT {HISTORY_ROWS}"
        )
        data = (r for r in self.run(history) if not str(r.get("operation", "")).upper().startswith(_NON_DATA_PREFIXES))
        change = next(data, None)
        now = self._clock()
        modified = None if change is None else datetime.fromtimestamp(int(change["epoch"]), UTC)
        result: dict[str, Any] = {
            "table": name,
            "last_modified": modified.isoformat() if modified else None,
            "operation": None if change is None else change["operation"],
            "version": None if change is None else int(change["version"]),
            "age_seconds": None if modified is None else round((now - modified).total_seconds(), 3),
        }
        if change is None:
            result["note"] = f"no data-changing entry in the last {HISTORY_ROWS} history records"
        limit = arguments.get("max_age_seconds")
        if limit is not None:
            stats = TableStats(name, last_modified=modified, note=result.get("note", ""))
            result["freshness"] = evaluate_freshness(stats, float(limit), now).to_dict()
        return result

    def query(self, arguments: Arguments) -> dict[str, Any]:
        """Run one guarded read-only statement with a row cap."""
        limit = int(arguments.get("limit", 100))
        query = guard_select(str(arguments["sql"]))
        if self.scope is not None:
            self.scope.refuse(query)
        statement = wrap(query, limit)
        rows = self.run(statement)
        return {"rows": rows, "row_count": len(rows), "limit": limit, "truncated": len(rows) >= limit}


def workspace_tools(workspace: Workspace) -> tuple[Tool, ...]:
    """Return the tools that read the workspace through ``workspace``."""
    run_id: Mapping[str, Any] = {"type": "integer", "description": "job run id or task run id"}
    return (
        Tool(
            "run_diagnosis",
            "Diagnose a Databricks job run (or one task run) from its id: state, failed tasks, the end of each "
            "traceback and log, with secrets redacted and workspace paths made repo-relative. Read-only.",
            {"run_id": run_id},
            workspace.run_diagnosis,
            required=("run_id",),
        ),
        Tool(
            "table_freshness",
            "Read when a Delta table last changed data (its history through the SQL warehouse) and, given "
            "max_age_seconds, whether it is fresh. Read-only.",
            {
                "table": {"type": "string", "description": "physical table name, catalog.schema.name"},
                "max_age_seconds": {"type": "number", "description": "freshness limit; omit for the age only"},
            },
            workspace.table_freshness,
            required=("table",),
        ),
        Tool(
            "query",
            "Run one read-only SQL statement (SELECT or WITH only; writes, DDL, grants, USE and SET are refused before "
            f"anything runs) on the SQL warehouse; returns at most `limit` rows (default 100, max {MAX_ROWS}).",
            {
                "sql": {"type": "string", "description": "one SELECT or WITH statement"},
                "limit": {"type": "integer", "description": f"row cap, 1..{MAX_ROWS} (default 100)"},
            },
            workspace.query,
            required=("sql",),
        ),
    )


__all__ = ["Workspace", "workspace_tools"]

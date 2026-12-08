"""Table tools of the MCP server: profile, compare and export, each reading a table only through the execution slice.

Statements run on the declared SQL warehouse through :class:`~bricksmith.mcp.workspace.Workspace`. Table and column
names are validated plain identifiers and quoted; slice values are escaped literals. The export is the one tool that
writes: it previews by default, and with ``apply`` it adds a new CSV file to a volume and refuses an existing one.
"""

from __future__ import annotations

import csv
import io
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ValidationError
from bricksmith.io.volumes import ArtifactStore, FilesApiVolumeClient, VolumeRef
from bricksmith.mcp.scope import plain_column, plain_table
from bricksmith.mcp.tools import Tool
from bricksmith.storage.sql import quote

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from bricksmith.io.volumes import VolumeClient
    from bricksmith.mcp.scope import Scope
    from bricksmith.mcp.tools import Arguments
    from bricksmith.mcp.workspace import Workspace

MAX_PROFILE_COLUMNS = 40
MAX_COMPARE_COLUMNS = 20
SAMPLE_KEYS = 10
DEFAULT_EXPORT_ROWS = 10_000
MAX_EXPORT_ROWS = 100_000
_UNORDERED = ("array", "map", "struct", "variant", "binary", "interval")


def _column_list(text: object, what: str) -> list[str]:
    names = [plain_column(part.strip()) for part in str(text).split(",") if part.strip()]
    if not names:
        msg = f"{what} must name at least one column"
        raise ValidationError(msg)
    return list(dict.fromkeys(names))


def _int(value: object) -> int:
    return int(str(value or 0))


def _files_client(client: Any) -> VolumeClient:  # noqa: ANN401 - a WorkspaceClient or a fake
    return FilesApiVolumeClient(client.files)


class TableTools:
    """Profile, compare and export over one workspace and one execution slice."""

    def __init__(
        self,
        workspace: Workspace,
        scope: Scope,
        *,
        volumes: Callable[[Any], VolumeClient] = _files_client,
    ) -> None:
        """Keep the workspace, the slice and the factory of the volume client (a test's override)."""
        self._workspace = workspace
        self._scope = scope
        self._volumes = volumes

    def _types(self, table: str) -> dict[str, str]:
        """Return the column names and types of ``table``, in order."""
        rows = self._workspace.run(f"DESCRIBE TABLE {quote(table)}")
        types: dict[str, str] = {}
        for row in rows:
            name = str(row.get("col_name") or "")
            if not name or name.startswith("#"):
                break
            types[name] = str(row.get("data_type") or "")
        if not types:
            msg = f"no columns found for {table}"
            raise ValidationError(msg)
        return types

    def _slice(self) -> str | None:
        return self._scope.label()

    def table_profile(self, arguments: Arguments) -> dict[str, Any]:
        """Return the row count and, per column, nulls, distinct count, minimum and maximum of a table's slice."""
        table = plain_table(arguments["table"])
        types = self._types(table)
        wanted = _column_list(arguments["columns"], "columns") if "columns" in arguments else list(types)
        missing = [c for c in wanted if c not in types]
        if missing:
            msg = f"{table} has no column {', '.join(missing)}"
            raise ValidationError(msg)
        shown = wanted[:MAX_PROFILE_COLUMNS]
        parts = ["COUNT(*) AS n_rows"]
        for index, name in enumerate(shown):
            column = f"t.{quote(name)}"
            parts.append(f"COUNT(*) - COUNT({column}) AS c{index}_nulls")
            if not types[name].lower().startswith(_UNORDERED):
                parts.append(f"approx_count_distinct({column}) AS c{index}_distinct")
                parts.append(f"CAST(MIN({column}) AS STRING) AS c{index}_min")
                parts.append(f"CAST(MAX({column}) AS STRING) AS c{index}_max")
        statement = f"SELECT {', '.join(parts)} FROM {self._scope.source(table)} AS t"  # noqa: S608 - quoted names
        (row,) = self._workspace.run(statement) or [{}]
        total = _int(row.get("n_rows"))
        columns: list[dict[str, Any]] = []
        for index, name in enumerate(shown):
            nulls = _int(row.get(f"c{index}_nulls"))
            columns.append({
                "name": name,
                "type": types[name],
                "nulls": nulls,
                "null_fraction": round(nulls / total, 6) if total else None,
                "distinct": None if f"c{index}_distinct" not in row else _int(row[f"c{index}_distinct"]),
                "min": row.get(f"c{index}_min"),
                "max": row.get(f"c{index}_max"),
            })  # fmt: skip
        return {
            "table": table,
            "slice": self._slice(),
            "rows": total,
            "columns": columns,
            "truncated_columns": len(wanted) > len(shown),
        }

    def _compare_columns(
        self, left: dict[str, str], right: dict[str, str], keys: list[str], arguments: Arguments
    ) -> list[str]:
        for key in keys:
            if key not in left or key not in right:
                msg = f"key {key} must be a column of both tables"
                raise ValidationError(msg)
        if "columns" in arguments:
            chosen = _column_list(arguments["columns"], "columns")
            absent = [c for c in chosen if c not in left or c not in right]
            if absent:
                msg = f"column {', '.join(absent)} must exist in both tables"
                raise ValidationError(msg)
        else:
            chosen = [c for c in left if c in right]
        return [c for c in chosen if c not in keys][:MAX_COMPARE_COLUMNS]

    def table_compare(self, arguments: Arguments) -> dict[str, Any]:
        """Return how two tables' slices differ: row counts, keys on one side only and differing values per column."""
        left_name, right_name = plain_table(arguments["left"]), plain_table(arguments["right"])
        keys = _column_list(arguments["keys"], "keys")
        left_types, right_types = self._types(left_name), self._types(right_name)
        columns = self._compare_columns(left_types, right_types, keys, arguments)
        left, right = self._scope.source(left_name), self._scope.source(right_name)
        counts = {
            side: _int(
                (self._workspace.run(f"SELECT COUNT(*) AS n FROM {source} AS t") or [{}])[0].get("n")  # noqa: S608
            )
            for side, source in (("left", left), ("right", right))
        }
        join = " AND ".join(f"l.{quote(k)} <=> r.{quote(k)}" for k in keys)
        both = "l._side IS NOT NULL AND r._side IS NOT NULL"
        differs = [f"NOT (l.{quote(c)} <=> r.{quote(c)})" for c in columns]
        parts = [
            "SUM(CASE WHEN r._side IS NULL THEN 1 ELSE 0 END) AS only_left",
            "SUM(CASE WHEN l._side IS NULL THEN 1 ELSE 0 END) AS only_right",
            f"SUM(CASE WHEN {both} THEN 1 ELSE 0 END) AS matched",
            *(f"SUM(CASE WHEN {both} AND {d} THEN 1 ELSE 0 END) AS d{i}" for i, d in enumerate(differs)),
        ]
        sources = (
            f"(SELECT *, 1 AS _side FROM {left}) AS l FULL OUTER JOIN "  # noqa: S608 - quoted names, escaped literals
            f"(SELECT *, 1 AS _side FROM {right}) AS r"
        )
        row = self._workspace.run(f"SELECT {', '.join(parts)} FROM {sources} ON {join}")[0]  # noqa: S608 - quoted names
        result: dict[str, Any] = {
            "left": left_name,
            "right": right_name,
            "slice": self._slice(),
            "keys": keys,
            "rows": counts,
            "only_left": _int(row.get("only_left")),
            "only_right": _int(row.get("only_right")),
            "matched": _int(row.get("matched")),
            "differing": {c: _int(row.get(f"d{i}")) for i, c in enumerate(columns)},
            "sample_differing_keys": [],
        }
        if any(result["differing"].values()):
            picked = ", ".join(f"l.{quote(k)} AS {quote(k)}" for k in keys)
            sample = (
                f"SELECT {picked} FROM {sources} ON {join} "  # noqa: S608 - quoted names
                f"WHERE {both} AND ({' OR '.join(differs)}) LIMIT {SAMPLE_KEYS}"
            )
            result["sample_differing_keys"] = self._workspace.run(sample)
        return result

    def _target(self, arguments: Arguments) -> tuple[ArtifactStore, str]:
        store = ArtifactStore(VolumeRef.parse(str(arguments["volume"])), self._volumes(self._workspace.client()))
        relative = str(arguments["path"])
        if not relative.lower().endswith(".csv"):
            msg = "path must end with .csv"
            raise ValidationError(msg)
        return store, relative

    def table_export(self, arguments: Arguments) -> dict[str, Any]:
        """Preview, or with ``apply`` write, the slice's first rows of a table as a new CSV file in a volume."""
        table = plain_table(arguments["table"])
        limit = int(arguments.get("limit", DEFAULT_EXPORT_ROWS))
        if not 1 <= limit <= MAX_EXPORT_ROWS:
            msg = f"limit must be between 1 and {MAX_EXPORT_ROWS}"
            raise ValidationError(msg)
        store, relative = self._target(arguments)
        path = store.path(relative)
        exists = store.exists(relative)
        apply = bool(arguments.get("apply", False))
        if apply and exists:
            msg = f"export refused: {path} already exists; the export never overwrites, give a new path"
            raise ValidationError(msg)
        rows = self._workspace.run(f"SELECT * FROM {self._scope.source(table)} AS t LIMIT {limit}")  # noqa: S608
        header = list(rows[0]) if rows else list(self._types(table))
        data = _csv(header, rows)
        result: dict[str, Any] = {
            "table": table,
            "slice": self._slice(),
            "path": path,
            "rows": len(rows),
            "columns": header,
            "bytes": len(data),
            "truncated": len(rows) >= limit,
            "exists": exists,
            "applied": False,
        }
        if apply:
            store.write(relative, data, overwrite=False)
            result["applied"] = True
        return result


def _csv(header: Sequence[str], rows: Sequence[dict[str, Any]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow("" if row.get(name) is None else row[name] for name in header)
    return buffer.getvalue().encode()


def table_tools(tools: TableTools) -> tuple[Tool, ...]:
    """Return the table tools bound to ``tools``."""
    table = {"type": "string", "description": "catalog.schema.name"}
    columns = {"type": "string", "description": "comma-separated columns (default: all)"}
    return (
        Tool(
            "table_profile",
            "Profile a table inside the execution slice: rows and, per column, nulls, distinct, min and max.",
            {"table": table, "columns": columns},
            tools.table_profile,
            required=("table",),
        ),
        Tool(
            "table_compare",
            "Compare two tables inside the slice on key columns: row counts, keys on one side, differing values.",
            {
                "left": table,
                "right": table,
                "keys": {"type": "string", "description": "comma-separated key columns"},
                "columns": columns,
            },
            tools.table_compare,
            required=("left", "right", "keys"),
        ),
        Tool(
            "table_export",
            "Export a table's slice as CSV to a new volume file; previews unless apply is true; never overwrites.",
            {
                "table": table,
                "volume": {"type": "string", "description": "catalog.schema.volume"},
                "path": {"type": "string", "description": "new relative .csv path in the volume"},
                "limit": {"type": "integer", "description": f"row cap, 1..{MAX_EXPORT_ROWS}"},
                "apply": {"type": "boolean", "description": "write the file (default: preview only)"},
            },
            tools.table_export,
            required=("table", "volume", "path"),
            idempotent=False,
            writes=True,
        ),
    )


__all__ = ["TableTools", "table_tools"]

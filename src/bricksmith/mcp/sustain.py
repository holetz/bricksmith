"""Sustainment tools of the MCP server: routine status, platform records and impact, costs and recent runs.

All read-only. A tool whose source is absent (no declared routine, no ledger, no platform store, no cost table, no
warehouse, no workspace) answers ``{"state": "unknown", "reason": ...}`` and never an empty success, so an agent cannot
read a missing source as a healthy one.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.errors import BricksmithError, ValidationError
from bricksmith.mcp.scope import plain_table
from bricksmith.mcp.tools import Tool
from bricksmith.storage.sql import quote

if TYPE_CHECKING:
    from collections.abc import Callable

    from bricksmith.mcp.tools import Arguments
    from bricksmith.mcp.workspace import Workspace

#: The most records or runs one answer carries.
MAX_ROWS = 50
MAX_WINDOW_DAYS = 366
UNKNOWN = "unknown"


def unknown(reason: str) -> dict[str, Any]:
    """Return the answer of a tool whose source is absent."""
    return {"state": UNKNOWN, "reason": reason}


def _limit(arguments: Arguments, default: int = MAX_ROWS) -> int:
    value = int(arguments.get("limit", default))
    if not 1 <= value <= MAX_ROWS:
        msg = f"limit must be between 1 and {MAX_ROWS}, got {value}"
        raise ValidationError(msg)
    return value


def routine_status(project: Path, arguments: Arguments, clock: Callable[[], datetime]) -> dict[str, Any]:
    """Return the declared routines with their last run, last state and overdue flag, read from the ledger."""
    from bricksmith.routines.config import load_routines  # noqa: PLC0415 - loaded where used
    from bricksmith.routines.ledger import LEDGER_PATH, JsonlLedgerStore  # noqa: PLC0415
    from bricksmith.routines.run import routine_status as status_of  # noqa: PLC0415

    routines = load_routines(project)
    name = arguments.get("name")
    if name is not None:
        if name not in routines:
            declared = ", ".join(sorted(routines)) or "none"
            msg = f"routine {name!r} is not declared in bricksmith.toml [routines] (declared: {declared})"
            raise ValidationError(msg)
        routines = {name: routines[name]}
    if not routines:
        return unknown("bricksmith.toml declares no [routines]")
    ledger = project / LEDGER_PATH
    if not ledger.is_file():
        return unknown(f"no routine ledger at {LEDGER_PATH.as_posix()}: no routine has run yet")
    store = JsonlLedgerStore(ledger)
    now = clock()
    statuses = [status_of(spec, store, now).to_dict() for spec in routines.values()]
    overdue = [s["name"] for s in statuses if s["overdue"] and s["enabled"]]
    return {"state": "overdue" if overdue else "ok", "overdue": overdue, "routines": statuses}


def platform_search(project: Path, arguments: Arguments, clock: Callable[[], datetime]) -> dict[str, Any]:
    """Return platform records (newest first, at most 50) and, with ``impact``, the untriaged findings."""
    from bricksmith.platformkb.config import load_config  # noqa: PLC0415 - loaded where used
    from bricksmith.platformkb.impact import build_report  # noqa: PLC0415
    from bricksmith.platformkb.store import Store, search  # noqa: PLC0415
    from bricksmith.platformkb.surface import project_surface  # noqa: PLC0415
    from bricksmith.platformkb.triage import Triage  # noqa: PLC0415

    config = load_config(project)
    store = Store(config.dir)
    records = store.load()
    if not records:
        return unknown(f"the platform store {config.dir.as_posix()} holds no records; run `bricksmith platform sync`")
    since = str(arguments.get("since") or "")
    if since:
        date.fromisoformat(since)
    query = str(arguments.get("query") or "").strip()
    found = search(records, query) if query else sorted(records, key=lambda r: r.sort_key, reverse=True)
    found = [r for r in found if r.published >= since][:MAX_ROWS]
    answer: dict[str, Any] = {"state": "ok", "count": len(found), "records": [r.to_dict() for r in found]}
    if arguments.get("impact"):
        window_since = since or (clock().date() - timedelta(days=30)).isoformat()
        report = build_report(records, project_surface(project), Triage(config.dir).load(), since=window_since)
        answer["impact"] = report.to_dict()
        answer["impact"]["triaged"] = len(report.triaged)
    return answer


class SustainTools:
    """The sustainment tools that read the workspace: the cost table through the SQL warehouse and the Jobs API."""

    def __init__(
        self, project: Path | str, workspace: Workspace, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        """Keep the project root, the workspace and the clock; nothing connects until a tool is called."""
        self._project = Path(project)
        self._workspace = workspace
        self._clock = clock

    def cost_overview(self, arguments: Arguments) -> dict[str, Any]:
        """Return the list-price spend of the last ``window_days`` days grouped by attribution, SKU or day.

        The statement is fixed (the date is computed here, the table name is a validated config value) and reads the
        table through the execution slice like the data tools; it accepts no SQL.
        """
        from bricksmith.costs.config import load_costs_config  # noqa: PLC0415 - loaded where used
        from bricksmith.costs.report import GROUPS, build  # noqa: PLC0415

        days = int(arguments.get("window_days", 30))
        if not 1 <= days <= MAX_WINDOW_DAYS:
            msg = f"window_days must be between 1 and {MAX_WINDOW_DAYS}, got {days}"
            raise ValidationError(msg)
        by = str(arguments.get("by", "attribution"))
        if by not in GROUPS:
            msg = f"by must be one of {', '.join(GROUPS)}, got {by!r}"
            raise ValidationError(msg)
        table = load_costs_config(self._project).table
        if not table:
            return unknown("bricksmith.toml declares no [costs] table")
        scope = self._workspace.scope
        source = scope.source(table) if scope is not None else quote(plain_table(table))
        as_of = self._clock().astimezone(UTC).date()
        since = as_of - timedelta(days=days - 1)
        statement = (
            "SELECT usage_date, sku_name, attribution, quantity, list_cost, currency "  # noqa: S608 - validated name
            f"FROM {source} WHERE usage_date >= CAST('{since.isoformat()}' AS DATE)"
        )
        try:
            rows = self._workspace.run(statement)
        except ValidationError as error:
            return unknown(error.message)
        if not rows:
            return unknown(f"the cost table {table} has no usage rows since {since.isoformat()}")
        return {"state": "ok", **build(rows, as_of=as_of, window_days=days, by=by)}

    def runs_recent(self, arguments: Arguments) -> dict[str, Any]:
        """Return the bundle's recent job runs with their result state, newest first, at most 50."""
        from bricksmith.portal.jobsource import JobsSource, bundle_name  # noqa: PLC0415 - loaded where used

        limit = _limit(arguments)
        bundle = bundle_name(self._project)
        if bundle is None:
            return unknown("databricks.yml names no bundle, so the runs of the project's jobs cannot be told apart")
        job, state = arguments.get("job"), arguments.get("state")
        try:
            listing = JobsSource(self._workspace.client(), profile="", bundle=bundle, now=self._clock).jobs()
        except BricksmithError as error:
            return unknown(error.message)
        runs = [
            {
                "run_id": run["run_id"], "job_id": run["job_id"], "job": item["name"], "started": run["started"],
                "duration_seconds": _seconds(run["started"], run["ended"]), "state": run["state"],
                "result": run["result"],
            }
            for item in listing["jobs"]
            for run in item["runs"]
            if job is None or str(job) in (item["name"], str(item["job_id"]))
            if state is None or run["state"] == state
        ]  # fmt: skip
        runs.sort(key=lambda r: r["started"], reverse=True)
        return {"state": "ok", "bundle": bundle, "count": len(runs[:limit]), "runs": runs[:limit]}


def _seconds(started: str, ended: str) -> int | None:
    if not started or not ended:
        return None
    return int((datetime.fromisoformat(ended) - datetime.fromisoformat(started)).total_seconds())


def sustain_tools(tools: SustainTools) -> tuple[Tool, ...]:
    """Return the sustainment tools that read the workspace through ``tools``."""
    return (
        Tool(
            "cost_overview",
            "Read what the project spent (list price) in the last window_days days, grouped by attribution, SKU or "
            "day, from the project cost table inside the execution slice. Takes no SQL; read-only. Answers state "
            "unknown when no cost table, warehouse or usage is available.",
            {
                "window_days": {"type": "integer", "description": f"days to cover, 1..{MAX_WINDOW_DAYS} (default 30)"},
                "by": {"type": "string", "enum": ["attribution", "sku", "day"], "description": "grouping"},
            },
            tools.cost_overview,
        ),
        Tool(
            "runs_recent",
            f"List the recent runs of the bundle's jobs, newest first, at most {MAX_ROWS}: ids, job name, start, "
            "duration and result state; never parameters or logs (diagnose one with run_diagnosis). Read-only.",
            {
                "job": {"type": "string", "description": "one job, by name or id"},
                "state": {"type": "string", "enum": ["running", "succeeded", "failed", "canceled", "skipped"]},
                "limit": {"type": "integer", "description": f"1..{MAX_ROWS} (default {MAX_ROWS})"},
            },
            tools.runs_recent,
        ),
    )


def offline_sustain_tools(
    project: Path | str, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> tuple[Tool, ...]:
    """Return the sustainment tools that read only files under ``project``."""
    root = Path(project)
    return (
        Tool(
            "routine_status",
            "Read the declared routines of bricksmith.toml with the last run, last state and overdue flag from the "
            "routine ledger. Answers state unknown when no routine is declared or none has run. Offline, read-only.",
            {"name": {"type": "string", "description": "one routine; omit for every declared routine"}},
            lambda a: routine_status(root, a, clock),
        ),
        Tool(
            "platform_search",
            "Search the stored platform release records (newest first, at most 50) by words, optionally since a date; "
            "with impact true, also the findings on the project's platform surface that nobody triaged. Offline, "
            "read-only; answers state unknown when the store is empty.",
            {
                "query": {"type": "string", "description": "words every record must hold; omit for the newest"},
                "since": {"type": "string", "description": "ISO date; records published on or after it"},
                "impact": {"type": "boolean", "description": "add the untriaged findings on the project surface"},
            },
            lambda a: platform_search(root, a, clock),
        ),
    )


__all__ = [
    "MAX_ROWS",
    "SustainTools",
    "offline_sustain_tools",
    "platform_search",
    "routine_status",
    "sustain_tools",
    "unknown",
]

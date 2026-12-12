"""Sustainment tools of the MCP server: routine status, platform records and impact, costs and recent runs.

All read-only. A tool whose source is absent (no declared routine, no ledger, no platform store, no cost table, no
warehouse, no workspace) answers ``{"state": "unknown", "reason": ...}`` and never an empty success, so an agent cannot
read a missing source as a healthy one.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ValidationError
from bricksmith.mcp.tools import Tool

if TYPE_CHECKING:
    from collections.abc import Callable

    from bricksmith.mcp.tools import Arguments

#: The most records or runs one answer carries.
MAX_ROWS = 50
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


__all__ = ["MAX_ROWS", "offline_sustain_tools", "platform_search", "routine_status", "unknown"]

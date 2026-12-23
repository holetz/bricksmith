"""The declared AI/BI (Lakeview) dashboards of a workspace, with owner, last update and source-table freshness.

The functions take a workspace client by duck typing (``lakeview.list``/``get``, ``permissions.get``, ``tables.get``)
and return plain dictionaries, so they run under fakes. A source table is a three-part name that a dataset query reads
after ``FROM`` or ``JOIN``; any other name (a view of the same schema, a table function) is listed as unresolved and
never guessed. A table whose last update cannot be read is ``unknown``, never ``fresh``: the panel does not claim data
arrived without a timestamp.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

DEFAULT_STALE_HOURS = 24.0
_COMMENTS = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
_SOURCE = re.compile(r"\b(?:from|join)\s+([`\w.\-]+)", re.IGNORECASE)
_CTE = re.compile(r"\b(\w+)\s+as\s*\(", re.IGNORECASE)
_PARTS = 3
_HEAVIEST = ("fresh", "unknown", "stale")  # the dashboard is as stale as its stalest table


def source_tables(serialized: str | None) -> tuple[list[str], list[str]]:
    """Return the (three-part tables, unresolved names) the datasets of a serialized dashboard read, in order."""
    try:
        document = json.loads(serialized or "{}")
    except ValueError:
        return [], []
    resolved: list[str] = []
    unresolved: list[str] = []
    for dataset in document.get("datasets", []) if isinstance(document, dict) else []:
        lines = dataset.get("queryLines") or [dataset.get("query") or ""]
        sql = _COMMENTS.sub(" ", "\n".join(str(line) for line in lines))
        ctes = {name.lower() for name in _CTE.findall(sql)}
        for raw in _SOURCE.findall(sql):
            name = raw.replace("`", "").rstrip(".")
            if name.lower() in ctes or not name:
                continue
            target = resolved if len(name.split(".")) == _PARTS else unresolved
            if name not in target:
                target.append(name)
    return resolved, unresolved


def _word(value: Any) -> str:  # noqa: ANN401 - an SDK enum or a string
    return str(getattr(value, "value", value) or "")


def owner_of(client: Any, dashboard_id: str) -> str:  # noqa: ANN401 - a WorkspaceClient
    """Return the principal holding ``IS_OWNER`` on the dashboard, or an empty string when it cannot be read."""
    try:
        acl = client.permissions.get("dashboards", dashboard_id).access_control_list or []
    except Exception:  # noqa: BLE001 - an unreadable ACL leaves the owner unknown, never fails the catalog
        return ""
    for entry in acl:
        if any(_word(p.permission_level) == "IS_OWNER" for p in entry.all_permissions or []):
            return entry.user_name or entry.service_principal_name or entry.group_name or ""
    return ""


def table_freshness(client: Any, name: str, now: datetime, stale_hours: float) -> dict[str, Any]:  # noqa: ANN401
    """Return the last update, age in hours and state word (``fresh``, ``stale``, ``unknown``) of one table."""
    try:
        updated = client.tables.get(name).updated_at
    except Exception as error:  # noqa: BLE001 - one unreadable table is its own state
        return {"name": name, "updated": None, "age_hours": None, "state": "unknown", "reason": type(error).__name__}
    if not updated:
        return {"name": name, "updated": None, "age_hours": None, "state": "unknown", "reason": "no update time"}
    moment = datetime.fromtimestamp(updated / 1000, UTC)
    age = max(0.0, (now - moment).total_seconds() / 3600)
    return {
        "name": name,
        "updated": moment.isoformat(),
        "age_hours": round(age, 1),
        "state": "stale" if age > stale_hours else "fresh",
        "reason": "",
    }


def _state(tables: list[dict[str, Any]], unresolved: list[str]) -> str:
    states = [t["state"] for t in tables] or ["unknown"]
    states += ["unknown"] if unresolved else []  # a source nobody read is never fresh
    return max(states, key=_HEAVIEST.index)


def catalog(
    client: Any,  # noqa: ANN401 - a WorkspaceClient
    declared: list[str],
    *,
    stale_hours: float = DEFAULT_STALE_HOURS,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return the dashboards of ``declared`` (names or ids) with their source tables; ``missing`` lists the rest."""
    now = now or datetime.now(UTC)
    wanted = set(declared)
    found = [d for d in client.lakeview.list() if d.dashboard_id in wanted or d.display_name in wanted]
    rows: list[dict[str, Any]] = []
    for item in sorted(found, key=lambda d: (d.display_name or "").lower()):
        full = client.lakeview.get(item.dashboard_id)
        tables, unresolved = source_tables(full.serialized_dashboard)
        fresh = [table_freshness(client, name, now, stale_hours) for name in tables]
        rows.append({
            "id": item.dashboard_id,
            "name": item.display_name or item.dashboard_id,
            "owner": owner_of(client, item.dashboard_id),
            "updated": item.update_time or "",
            "lifecycle": _word(item.lifecycle_state),
            "path": item.path or "",
            "tables": fresh,
            "unresolved": unresolved,
            "state": _state(fresh, unresolved),
        })  # fmt: skip
    seen = {r["id"] for r in rows} | {r["name"] for r in rows}
    return {"dashboards": rows, "missing": [d for d in declared if d not in seen], "stale_hours": stale_hours}


__all__ = ["DEFAULT_STALE_HOURS", "catalog", "owner_of", "source_tables", "table_freshness"]

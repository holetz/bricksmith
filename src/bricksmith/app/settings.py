"""Monitoring parameters from the app: read, preview, propose, approve and reject settings rows.

The rules live in :mod:`bricksmith.monitor.settings` and the table in :mod:`bricksmith.monitor.settings_ops`; this
module maps a request to them. A change is proposed by an operator: validated with the run's parser, classified
against the value in effect, previewed over the entity's stored results and appended — ``applied`` when it tightens,
``proposed`` when it relaxes. An approver who is not the proposal's author approves or rejects it. The author of every
row is the forwarded identity, never a field of the body, and ``seen`` (the ``change_id`` of the latest row of the
parameter the user saw) refuses a change over a newer one with ``409``.

The value in effect, the open proposals and the latest row are each asked of the table, so their age does not matter.
The reads of one request are not one snapshot: the preview reads ``seen`` before the value in effect and a proposal
reads it after, so a change written between them is refused and never passes unseen.

Nothing here imports FastAPI at import time; :func:`register` adds the routes to an app the server built. Like the
server, the module defers no annotation, so FastAPI reads the ``Request`` class of each route.
"""

import json
from typing import TYPE_CHECKING, Any

from bricksmith.app.guards import Refused
from bricksmith.app.writeback import Conflict
from bricksmith.monitor.operations import SeriesRead
from bricksmith.monitor.persistence import PersistencePolicy
from bricksmith.monitor.settings import (
    KINDS,
    PERSISTENCE,
    Change,
    SelfApprovalError,
    SupersededError,
    body_of,
    classify,
    day_of,
    decide,
    diff,
    effective,
    preview,
    propose,
    validate,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from fastapi import FastAPI, Request

    from bricksmith.app.server import Workspace
    from bricksmith.monitor.settings_ops import SettingsOperations

type SettingsFor = Callable[[str | None], SettingsOperations]
_HISTORY = 200  # the changes the history lists
_UNREAD = (
    "The stored series could not be read: the operations of this monitor have no read_series. "
    "What this change would do to the colors and the alerts is not known."
)


def _shown(row: "Mapping[str, Any]") -> dict[str, Any]:
    """Return a settings row with its body decoded for the page."""
    return {**row, "body": body_of(row)}


def _need(data: "Mapping[str, str]", *names: str) -> None:
    missing = [k for k in names if not data.get(k)]
    if missing:
        raise Refused(400, f"missing: {', '.join(missing)}")


def _body(data: "Mapping[str, str]") -> object:
    try:
        return json.loads(data.get("body") or "")
    except ValueError:
        raise Refused(400, "body must be the parameter's value as JSON text") from None


def _either(*reads: SeriesRead) -> dict[str, Any] | None:
    """Return the cut that holds for all of ``reads`` together: the latest start among the ones that were cut."""
    return max((r.cut for r in reads if r.cut), key=lambda cut: cut["since"], default=None)


class SettingsDesk:
    """The settings routes' work: one settings table per caller, the workspace's identity, roles and clock."""

    def __init__(self, work: "Workspace", settings_for: "SettingsFor | None") -> None:
        """Bind the workspace (identity, roles, monitors, clock) and the factory of the settings table."""
        self.work, self.settings_for = work, settings_for

    def _table(self, request: "Request", role: str) -> "tuple[SettingsOperations, str]":
        if self.settings_for is None:
            raise Refused(404, "no settings table is configured (start the app with --settings-table)")
        who, token = self.work.caller(request, role)
        return self.settings_for(token), who.email

    def read(self, request: "Request") -> dict[str, Any]:
        """Return, for one monitor and entity, the settings in effect today, the open proposals and the history.

        ``effective_cut``, ``pending_cut`` and ``history_cut`` say where each list starts when its read reached its
        bound; ``cut`` is the one of the first two, which decide what applies and what waits.
        """
        table, _who = self._table(request, "viewer")
        query = request.query_params
        monitor, name = query.get("monitor") or "", query.get("name") or ""
        if monitor not in KINDS or not name:
            raise Refused(400, f"monitor ({' or '.join(KINDS)}) and name are required")
        today = self.work.clock()[:10]
        waiting = table.open_proposals(monitor, name)
        past = table.read(monitor, name, limit=_HISTORY)
        held = table.in_force(monitor, name, today)
        in_force = [_shown(r) for _, r in sorted(effective(held.points, monitor, name, today).items())]
        return {"settings": {
            "kinds": list(KINDS[monitor]), "effective": in_force, "pending": [_shown(r) for r in waiting.points],
            "history": [_shown(r) for r in reversed(past.points)], "today": today, "cut": _either(held, waiting),
            "effective_cut": held.cut, "pending_cut": waiting.cut, "history_cut": past.cut,
        }}  # fmt: skip

    def _change(self, data: dict[str, str]) -> Change:
        _need(data, "monitor", "name", "kind")
        return Change(
            monitor=data["monitor"], entity=data["name"], kind=data["kind"], key=data.get("key", "").strip(),
            body=_body(data), reason=data.get("reason", ""), effective_from=data.get("effective_from", ""),
        )  # fmt: skip

    def _series(self, request: "Request", change: Change) -> SeriesRead | None:
        """Return the stored series, or ``None`` when this app has no way to read it."""
        monitors, _who = self.work.monitors(request, "viewer")
        read: Any = getattr(monitors.get(change.monitor), "read_series", None)
        return None if read is None else read(change.entity)

    def assess(self, request: "Request", data: dict[str, str], role: str = "operator") -> dict[str, Any]:
        """Return what a change would do: the value in effect, the direction, the diff and the replay preview."""
        table, _who = self._table(request, role)
        change = self._change(data)
        stored = validate(change.monitor, change.kind, change.key, change.body)
        newest = table.newest_of(change.monitor, change.entity, change.kind, change.key)  # before the value in effect
        start = day_of(change.effective_from or self.work.clock(), "effective_from")
        read = table.in_force(change.monitor, change.entity, start)
        found = effective(read.points, change.monitor, change.entity, start)
        old = found.get((change.kind, change.key))
        before = body_of(old) if old is not None else None
        held = found.get((PERSISTENCE, ""))
        policy = PersistencePolicy.from_dict(body_of(held)) if held is not None else None
        series = self._series(request, change)
        report = preview(
            change.monitor, change.entity, change.kind, change.key, old=before, new=stored,
            series=series.points if series else (), persistence=policy,
        )  # fmt: skip
        if series is None and report["supported"]:  # an empty replay would read as "nothing changes"
            report = {"supported": False, "note": _UNREAD}
        return {
            "current": _shown(old) if old is not None else None,
            "direction": classify(change.monitor, change.kind, change.key, old, stored),
            "diff": diff(before, stored),
            "preview": report,
            "cut": series.cut if series else None,  # the preview judged only the periods the read brought
            "settings_cut": read.cut,  # the value in effect is not known when it is not among these
            "persistence_found": held is not None,  # else the alerts were replayed with the default policy
            "seen": (newest or {}).get("change_id", ""),
        }

    def propose(self, request: "Request", data: dict[str, str]) -> dict[str, Any]:
        """Append a change: applied when it tightens the value in effect, proposed for an approver when it relaxes."""
        table, author = self._table(request, "operator")
        change = self._change(data)
        _need(data, "reason")
        now = self.work.clock()
        start = day_of(change.effective_from or now, "effective_from")
        rows = table.in_force(change.monitor, change.entity, start).points
        newest = table.newest_of(change.monitor, change.entity, change.kind, change.key)  # after the value in effect
        if "seen" in data and data["seen"] != (newest or {}).get("change_id", ""):
            raise Conflict(newest or {})
        row = propose(rows, change, author=author, created_at=now)
        before = effective(rows, change.monitor, change.entity, row["effective_from"]).get((change.kind, change.key))
        table.append(row)
        return {"change": _shown(row), "diff": diff(body_of(before) if before else None, body_of(row))}

    def decide(self, request: "Request", data: dict[str, str], *, approve: bool) -> dict[str, Any]:
        """Approve or reject a pending proposal; the approver is never its author."""
        table, author = self._table(request, "approver")
        _need(data, "change_id", "reason")
        rows = table.open_proposals(change_id=data["change_id"]).points
        for proposal in rows[:1]:  # with the latest row of its parameter, which tells a proposal that was superseded
            newest = table.newest_of(
                proposal["monitor"], proposal["entity"], proposal["kind"], str(proposal.get("key") or "")
            )
            rows = [*rows, *([newest] if newest else [])]
        try:
            row = decide(rows, data["change_id"], approve=approve, author=author, reason=data["reason"],
                         created_at=self.work.clock())  # fmt: skip
        except SelfApprovalError as error:
            raise Refused(403, error.message) from None
        except SupersededError as error:
            raise Conflict(error.newer) from None
        table.append(row)
        return {"change": _shown(row)}


def register(
    app: "FastAPI", desk: SettingsDesk, answer: "Callable[..., Any]", change: "Callable[..., Any]", prefix: str = "/api"
) -> None:
    """Add the settings routes under ``prefix``; ``answer`` and ``change`` are the server's reply and write helpers."""
    from fastapi import Request  # noqa: PLC0415 - the app extra; the routes' annotation, read by FastAPI
    from fastapi.responses import Response  # noqa: PLC0415

    @app.get(f"{prefix}/settings")
    def settings_read(request: Request) -> Response:
        return answer(request, lambda: desk.read(request))

    @app.post(f"{prefix}/settings/preview")
    async def settings_preview(request: Request) -> Response:
        return await change(request, lambda d: desk.assess(request, d))

    @app.post(f"{prefix}/settings/propose")
    async def settings_propose(request: Request) -> Response:
        return await change(request, lambda d: desk.propose(request, d))

    @app.post(f"{prefix}/settings/approve")
    async def settings_approve(request: Request) -> Response:
        return await change(request, lambda d: desk.decide(request, d, approve=True))

    @app.post(f"{prefix}/settings/reject")
    async def settings_reject(request: Request) -> Response:
        return await change(request, lambda d: desk.decide(request, d, approve=False))


__all__ = ["SettingsDesk", "SettingsFor", "register"]

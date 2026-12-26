"""The rules of a decision written from the monitoring app: time-boxed ignore and snooze, versions, the pending overlay.

The app stores no new kind of row. ``ignore`` and ``snooze`` are the page's names for a ``risk_accepted`` action with an
end date (:func:`translate`): an ignore ends within the project's window (default 7 days, at most 90), a snooze within
3 days and its reason says so. A write may carry ``seen``, the id of the latest decision the user saw on that alert or
mark selector; :func:`check` turns a repeated write into a no-op and refuses one made over a newer decision. Until a run
folds them, the decisions newer than the latest finished run are overlaid on the alerts read (:func:`overlay`) with the
shared fold of :mod:`bricksmith.monitor.actions` and flagged ``pending``.

Pure: no web framework and no client, so the rules are tested alone and the routes only wire them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

from bricksmith.app.guards import Refused
from bricksmith.errors import UsageError
from bricksmith.monitor.actions import RISK_ACCEPTED, apply_actions, latest_actions, order_key

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

IGNORE = "ignore"
SNOOZE = "snooze"
#: The decision kinds the app accepts besides the stored actions; each becomes a ``risk_accepted`` row.
APP_KINDS = (IGNORE, SNOOZE)
SNOOZE_PREFIX = "snooze: "
MAX_IGNORE_DAYS = 90
#: What makes two decisions the same: a write equal to the latest row on these columns is not written again.
ACTION_CONTENT = ("action", "reason", "author", "valid_until", "resolution")
MARK_CONTENT = ("mark", "reason", "author", "valid_until")


@dataclass(frozen=True)
class Policy:
    """The acceptance window of a project: the ignore default and maximum, and the snooze maximum (days)."""

    ignore_days: int = 7
    ignore_max_days: int = MAX_IGNORE_DAYS
    snooze_max_days: int = 3

    def __post_init__(self) -> None:
        """Refuse a window that is empty, unbounded or whose default exceeds its maximum."""
        if not 1 <= self.ignore_max_days <= MAX_IGNORE_DAYS:
            msg = f"the ignore maximum must be 1 to {MAX_IGNORE_DAYS} days, not {self.ignore_max_days}"
            raise UsageError(msg)
        if not 1 <= self.ignore_days <= self.ignore_max_days:
            msg = f"the ignore default must be 1 to {self.ignore_max_days} days, not {self.ignore_days}"
            raise UsageError(msg)
        if not 1 <= self.snooze_max_days <= self.ignore_max_days:
            msg = f"the snooze maximum must be 1 to {self.ignore_max_days} days, not {self.snooze_max_days}"
            raise UsageError(msg)

    def payload(self, today: str) -> dict[str, Any]:
        """Return what the page needs to pre-fill and bound its date fields."""
        day = date.fromisoformat(today[:10])
        return {
            "today": day.isoformat(),
            "ignore_days": self.ignore_days,
            "ignore_max_days": self.ignore_max_days,
            "snooze_max_days": self.snooze_max_days,
            "ignore_until": (day + timedelta(days=self.ignore_days)).isoformat(),
        }


def _until(data: Mapping[str, str], today: date) -> date:
    """Return the end date a decision names, by ``valid_until`` or by ``days`` from today."""
    if data.get("valid_until") and data.get("days"):
        raise Refused(400, "give valid_until or days, not both")
    if data.get("days"):
        days = data["days"]
        if not days.isdigit():
            raise Refused(400, f"days must be a whole number, got {days!r}")
        return today + timedelta(days=int(days))
    if not data.get("valid_until"):
        raise Refused(400, "an acceptance needs an end date (valid_until or days)")
    try:
        return date.fromisoformat(data["valid_until"])
    except ValueError:
        raise Refused(400, f"valid_until must be an ISO date (YYYY-MM-DD), got {data['valid_until']!r}") from None


def translate(data: Mapping[str, str], policy: Policy, today: str) -> dict[str, str]:
    """Return the decision as the stored action fields: ``ignore`` and ``snooze`` become a bounded ``risk_accepted``.

    Every acceptance needs an end date from today to the window's maximum (``ignore`` and a plain ``risk_accepted``:
    the ignore maximum; ``snooze``: the snooze maximum); a snooze's reason is labelled ``snooze:``. Other actions pass
    through unchanged, ``days`` aside, and the monitor's row function validates them.
    """
    out = {k: v for k, v in data.items() if k != "days"}
    kind = data.get("action", "")
    if kind not in (*APP_KINDS, RISK_ACCEPTED):
        if data.get("days"):
            raise Refused(400, f"{kind or 'the action'} takes no days")
        return out
    day = date.fromisoformat(today[:10])
    until = _until(data, day)
    cap = policy.snooze_max_days if kind == SNOOZE else policy.ignore_max_days
    if until < day:
        raise Refused(400, f"the end date {until.isoformat()} is before today ({day.isoformat()})")
    if until > day + timedelta(days=cap):
        name = "a snooze" if kind == SNOOZE else "an acceptance"
        raise Refused(400, f"{name} ends at most {cap} days from today ({(day + timedelta(days=cap)).isoformat()})")
    out["action"], out["valid_until"] = RISK_ACCEPTED, until.isoformat()
    if kind == SNOOZE and not out.get("reason", "").startswith(SNOOZE_PREFIX) and out.get("reason", "").strip():
        out["reason"] = SNOOZE_PREFIX + out["reason"].strip()
    return out


class Conflict(Refused):
    """A write over a decision newer than the one the user saw: ``409`` with the newer row."""

    def __init__(self, newer: Mapping[str, Any]) -> None:
        """Carry the newer row the user has not seen."""
        super().__init__(409, "a newer decision exists; reload and decide again")
        self.newer = dict(newer)


class Stopped(Refused):
    """A write of several decisions that failed midway: ``502`` with what the answer of a whole write would add."""

    def __init__(self, message: str, more: Mapping[str, Any]) -> None:
        """Carry the fields of :func:`others` for the rows that were written."""
        super().__init__(502, message)
        self.more = dict(more)


def _same(latest: Mapping[str, Any], wanted: Mapping[str, Any], columns: tuple[str, ...]) -> bool:
    def norm(column: str, value: object) -> str:
        text = "" if value is None else str(value)
        return text[:10] if column == "valid_until" else text

    return all(norm(c, latest.get(c)) == norm(c, wanted.get(c)) for c in columns)


def check(
    latest: Mapping[str, Any] | None,
    wanted: Mapping[str, Any],
    seen: str | None,
    *,
    id_column: str = "action_id",
    content: tuple[str, ...] = ACTION_CONTENT,
) -> bool:
    """Return whether ``wanted`` repeats ``latest`` (nothing to write); refuse it over a decision the user did not see.

    ``seen`` is the id of the latest decision the user saw (``""``: none); ``None`` skips the version check. A repeat
    of the latest decision is accepted whatever ``seen`` says, so a retried click is one row.
    """
    if latest is not None and _same(latest, wanted, content):
        return True
    if seen is None:
        return False
    current = "" if latest is None else str(latest.get(id_column) or "")
    if current != seen:
        raise Conflict(latest or {})
    return False


def others(
    stored: Iterable[Mapping[str, Any]],
    mine: Mapping[str, Any],
    seen: Mapping[str, Any] | None,
    entity: str,
    there: Iterable[Mapping[str, Any]] = (),
) -> dict[str, Any] | None:
    """Return the decisions on the alert of ``mine`` that its check did not see, or ``None`` when there is none.

    ``stored`` is read after ``mine`` was appended and ``seen`` is the latest decision the check read. Two processes can
    both pass the check before either appends; each one appends first and reads after, so at least the later of the two
    finds the other's row. Every row from the time of ``seen`` on is looked at, because the latest can be ``mine``. A
    row of ``there`` that the fold ranks before ``seen`` is not one of them. ``there`` is the history read when the
    write was checked, which holds what was stored before this write was made; where that read failed, the caller
    passes ``stored``, since any of those rows may have been there already.
    ``counts`` is the decision the next run folds, by the rule of the fold (:func:`latest_actions`: the time, then the
    id), and ``yours`` says whether it is ``mine``.
    """
    alert_id, name = str(mine["alert_id"]), str(mine[entity])
    rows = [r for r in stored if str(r.get("alert_id") or "") == alert_id and str(r.get(entity) or "") == name]
    known = {str(r.get("action_id") or "") for r in (mine, seen or {})}
    since = order_key(seen)[:2] if seen else None
    if seen:
        known |= {str(r.get("action_id") or "") for r in there if order_key(r) < order_key(seen)}
    found = {
        str(r.get("action_id") or ""): dict(r)
        for r in rows
        if str(r.get("action_id") or "") not in known and (since is None or order_key(r)[:2] >= since)
    }
    if not found:
        return None
    counts = latest_actions([*rows, mine], name, entity)[alert_id]
    return {
        "name": name,
        "alert_id": alert_id,
        "decisions": sorted(found.values(), key=order_key),
        "counts": counts,
        "yours": counts.get("action_id") == mine.get("action_id"),
    }


def latest_run(runs: Iterable[Mapping[str, Any]]) -> str:
    """Return the ``finished_at`` of the latest finished run (``""`` when none finished)."""
    finished = [r for r in runs if r.get("finished_at")]
    if not finished:
        return ""
    return str(max(finished, key=lambda r: order_key({"created_at": r["finished_at"]}))["finished_at"])


def overlay(
    alerts: Iterable[Mapping[str, Any]],
    actions: Iterable[Mapping[str, Any]],
    runs: Iterable[Mapping[str, Any]],
    entity: str,
    today: str,
) -> list[dict[str, Any]]:
    """Return ``alerts`` with ``seen`` (their latest decision's id) and the decisions no run folded yet, ``pending``.

    A decision is pending when it was written after the latest finished run of its entity (every decision, when none
    finished). A pending decision is folded with the shared rule on ``today``: its state becomes ``effective_state``.
    """
    rows = [dict(a) for a in alerts]
    pool = list(actions)
    by_entity: dict[str, list[Mapping[str, Any]]] = {}
    for run in runs:
        by_entity.setdefault(str(run.get(entity) or ""), []).append(run)
    names = {str(a.get(entity) or "") for a in rows}
    decided = {name: latest_actions(pool, name, entity) for name in names}
    out: list[dict[str, Any]] = []
    for alert in rows:
        name = str(alert.get(entity) or "")
        alert_id = str(alert.get("alert_id") or "")
        latest = decided[name].get(alert_id) if alert_id else None
        alert["seen"] = str(latest.get("action_id") or "") if latest else ""
        since = latest_run(by_entity.get(name, ()))
        pending = latest is not None and (not since or order_key(latest) > order_key({"created_at": since}))
        alert["pending"] = pending
        if pending and latest is not None:
            resolution = "resolution" in latest
            fold = apply_actions([{**alert, "state": "open"}], [latest], today, entity, resolution=resolution)[0]
            alert |= {k: v for k, v in fold.items() if k not in ("state", "seen", "pending")}
            alert["effective_state"] = fold["state"]
        out.append(alert)
    return out


__all__ = [
    "ACTION_CONTENT",
    "APP_KINDS",
    "IGNORE",
    "MARK_CONTENT",
    "MAX_IGNORE_DAYS",
    "SNOOZE",
    "SNOOZE_PREFIX",
    "Conflict",
    "Policy",
    "Stopped",
    "check",
    "latest_run",
    "others",
    "overlay",
    "translate",
]

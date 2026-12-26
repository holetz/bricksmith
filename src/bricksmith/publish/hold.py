"""The hold of a publication group the gate stopped: a state, a notice, and release or discard by a named person.

A staged run whose tables do not pass the publication gate (:mod:`bricksmith.quality.publication_gate`) is not a
failed run: it is *held*. The :class:`HoldRecord` says what was held and why, and the group publishes only after a
named person releases it with a reason (:func:`release`); the alternative is to discard it and drop its staging
tables (:func:`discard`). Nothing here releases automatically, and the person is recorded, not authenticated.

``held -> released -> published``, or ``held|released -> discarded``; every other move is refused.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith._jsonl import new_line
from bricksmith.errors import AuthorizationError, PlanError
from bricksmith.publish.plan import Destination

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.publish.plan import PublishPlan
    from bricksmith.quality.publication_gate import GateReport

HOLD_VERSION = 1
HELD = "held"
RELEASED = "released"
DISCARDED = "discarded"
PUBLISHED = "published"
_STATES = (HELD, RELEASED, DISCARDED, PUBLISHED)
_FAILED = "failed"
_NOT_VERIFIED = "not_verified"
_PASSED = "passed"
_NO_VERDICT = "no verdict for this table in the gate report"


@dataclass(frozen=True)
class HeldTable:
    """A table of the group the gate did not pass, with its status and the reasons."""

    table: str
    status: str
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {"reasons": list(self.reasons), "status": self.status, "table": self.table}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> HeldTable:
        """Rebuild a held table from :meth:`to_dict` output."""
        return cls(str(data["table"]), str(data["status"]), tuple(str(r) for r in data["reasons"]))


@dataclass(frozen=True)
class Decision:
    """Who decided (release or discard), why, and when."""

    by: str
    reason: str
    at: str

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {"at": self.at, "by": self.by, "reason": self.reason}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Decision:
        """Rebuild a decision from :meth:`to_dict` output."""
        return cls(str(data["by"]), str(data["reason"]), str(data["at"]))


@dataclass(frozen=True)
class HoldRecord:
    """A publication group stopped by the gate: what, why, and who released or discarded it."""

    plan_fingerprint: str
    group: str
    gate_fingerprint: str
    destinations: tuple[Destination, ...]
    held: tuple[HeldTable, ...]
    state: str = HELD
    held_at: str = ""
    released: Decision | None = None
    discarded: Decision | None = None

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form; a decision appears only once made."""
        data: dict[str, object] = {
            "destinations": [d.to_dict() for d in self.destinations],
            "gate_fingerprint": self.gate_fingerprint,
            "group": self.group,
            "held": [h.to_dict() for h in self.held],
            "held_at": self.held_at,
            "plan_fingerprint": self.plan_fingerprint,
            "state": self.state,
            "version": HOLD_VERSION,
        }
        if self.released:
            data["released"] = self.released.to_dict()
        if self.discarded:
            data["discarded"] = self.discarded.to_dict()
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> HoldRecord:
        """Rebuild a record, refusing an unknown version or state."""
        if data.get("version") != HOLD_VERSION:
            msg = f"unsupported hold record version {data.get('version')!r}; expected {HOLD_VERSION}"
            raise PlanError(msg)
        if data.get("state") not in _STATES:
            msg = f"hold record has an unknown state {data.get('state')!r}"
            raise PlanError(msg)
        return cls(
            str(data["plan_fingerprint"]),
            str(data["group"]),
            str(data["gate_fingerprint"]),
            tuple(Destination(**d) for d in data["destinations"]),
            tuple(HeldTable.from_dict(h) for h in data["held"]),
            str(data["state"]),
            str(data.get("held_at", "")),
            Decision.from_dict(data["released"]) if "released" in data else None,
            Decision.from_dict(data["discarded"]) if "discarded" in data else None,
        )

    def to_json(self) -> str:
        """Return sorted, indented JSON."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"

    @classmethod
    def from_json(cls, text: str) -> HoldRecord:
        """Rebuild a record from :meth:`to_json` output."""
        return cls.from_dict(json.loads(text))


def _reasons(verdict: Mapping[str, Any]) -> tuple[str, ...]:
    items = [i for i in verdict["items"] if i["status"] != _PASSED]
    lines = [f"{i['kind']} {i['name']}: {i['status']}" + (f" ({i['reason']})" if i["reason"] else "") for i in items]
    return tuple(lines) or (f"table is {verdict['status']}",)


def evaluate_hold(plan: PublishPlan, report: GateReport, *, at: str) -> HoldRecord | None:
    """Return the hold of ``plan``'s group, or ``None`` when the gate lets it publish.

    Only the group's tables are judged: one that failed is held, one not verified is held unless the report
    allows unverified tables, and one the report has no verdict for counts as not verified.
    """
    by_table = {v.table: v.to_dict() for v in report.verdicts}
    held: list[HeldTable] = []
    for destination in plan.destinations:
        verdict = by_table.get(destination.consumed)
        if verdict is None:
            held.append(HeldTable(destination.consumed, _NOT_VERIFIED, (_NO_VERDICT,)))
        elif verdict["status"] == _FAILED or (verdict["status"] == _NOT_VERIFIED and not report.allow_unverified):
            held.append(HeldTable(destination.consumed, str(verdict["status"]), _reasons(verdict)))
    if not held:
        return None
    return HoldRecord(plan.plan_fingerprint, plan.group, report.fingerprint, plan.destinations, tuple(held), HELD, at)


def _decision(record: HoldRecord, allowed: tuple[str, ...], verb: str, who: tuple[str, str, str]) -> Decision:
    by, reason, at = who
    if record.state not in allowed:
        msg = f"cannot {verb} a hold that is {record.state}"
        raise PlanError(msg)
    if not by.strip():
        msg = f"{verb} needs the name of the person ({verb} --by)"
        raise PlanError(msg)
    if not reason.strip():
        msg = f"{verb} needs a reason ({verb} --reason)"
        raise PlanError(msg)
    return Decision(by.strip(), reason.strip(), at)


def release(record: HoldRecord, *, by: str, reason: str, at: str) -> HoldRecord:
    """Release a held group to a named person's account; it publishes with the next ``publish --apply``."""
    decision = _decision(record, (HELD,), "release", (by, reason, at))
    return replace(record, state=RELEASED, released=decision)


def discard(record: HoldRecord, *, by: str, reason: str, at: str) -> HoldRecord:
    """Mark a held or released group discarded (its staging tables are dropped by the caller)."""
    decision = _decision(record, (HELD, RELEASED), "discard", (by, reason, at))
    return replace(record, state=DISCARDED, discarded=decision)


def mark_published(record: HoldRecord) -> HoldRecord:
    """Mark a released group published after its publication succeeded."""
    if record.state != RELEASED:
        msg = f"cannot mark a hold that is {record.state} as published"
        raise PlanError(msg)
    return replace(record, state=PUBLISHED)


def check_matches(record: HoldRecord, plan: PublishPlan, report: GateReport) -> None:
    """Refuse a hold that was written for another plan, group or gate report."""
    if (record.plan_fingerprint, record.group, record.gate_fingerprint) != (
        plan.plan_fingerprint,
        plan.group,
        report.fingerprint,
    ):
        msg = "the hold record belongs to another staged plan, group or gate report; run the gate again"
        raise PlanError(msg)


def require_released(record: HoldRecord, plan: PublishPlan, report: GateReport) -> None:
    """Refuse to publish past a failing gate unless the matching hold was released."""
    check_matches(record, plan, report)
    if record.state != RELEASED:
        msg = f"the group is {record.state}; publication needs the hold released by a named person"
        raise AuthorizationError(msg)


@dataclass(frozen=True)
class Notice:
    """What a person must be told about a hold: what was held and why, and what can follow."""

    kind: str
    text: str
    record: HoldRecord

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {"hold": self.record.to_dict(), "kind": self.kind, "text": self.text}


def notice_for(record: HoldRecord, hold: str = "HOLD") -> Notice:
    """Build the notice of the record's state: what was held, why, and the commands that can follow."""
    short = record.plan_fingerprint[:12]
    if record.state == HELD:
        lines = [f"HELD: group {record.group} of staged run {short} was not published ({len(record.held)} tables)"]
        for table in record.held:
            lines.append(f"  {table.table}: {table.status}")
            lines += [f"    {reason}" for reason in table.reasons]
        lines += [
            f"release: bricksmith publish release --hold {hold} --by NAME --reason TEXT",
            f"discard: bricksmith publish discard --hold {hold} --by NAME --reason TEXT --apply",
        ]
    else:
        decision = record.released if record.state == RELEASED else record.discarded
        who = f" by {decision.by}: {decision.reason}" if decision else ""
        lines = [f"{record.state.upper()}: group {record.group} of staged run {short}{who}"]
    return Notice(record.state, "\n".join(lines), record)


class Notifier(Protocol):
    """Where a notice goes; a project wires its chat or mail here."""

    def send(self, notice: Notice) -> None:
        """Deliver the notice."""
        ...


class FileNotifier:
    """Append each notice as one JSON line to a file."""

    def __init__(self, path: Path | str) -> None:
        """Remember the file; it is created on the first notice."""
        self.path = Path(path)

    def send(self, notice: Notice) -> None:
        """Append the notice."""
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(new_line(self.path) + json.dumps(notice.to_dict(), sort_keys=True) + "\n")

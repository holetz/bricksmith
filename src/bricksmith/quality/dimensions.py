"""Declared quality dimensions: which dimensions a project covers, with what evidence, and where the gaps are.

A project declares a closed list of ``dimensions`` (completeness, timeliness, traceability, ...), the ``evidence`` that
serves each one and optional per-dataset ``deadlines``. :func:`parse` validates the declaration; :func:`evaluate` reads
one :class:`Observation` per evidence through an injected ``observe`` function and answers the state of each evidence
(``proven``, ``failing``, ``stale``, ``missing`` or ``unread``) and of each dimension (its heaviest evidence state, or
``uncovered`` when nothing serves it). :func:`ledger_probe` is the default probe: a JSON ledger of outcomes, plus the
existence of a file for a ``document``, which is judged by that file alone, whatever the ledger holds. A ledger row
that cannot be read is counted. The other evidence whose ``ref`` it names stays ``failing`` when the newest outcome that
was read is a failure, and is ``unread`` otherwise.
"""

# ruff: noqa: EM101, EM102, TRY003 - configuration errors carry their own specific messages

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ConfigError
from bricksmith.quality.days import day_of
from bricksmith.quality.days import today as local_today

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

PROVEN = "proven"
FAILING = "failing"
STALE = "stale"
MISSING = "missing"
#: The place where the outcome is recorded, or a row of it, could not be read, so nothing is known of the evidence.
UNREAD = "unread"
UNCOVERED = "uncovered"
#: Evidence states, heaviest first; a dimension is as heavy as its heaviest evidence.
STATES = (FAILING, STALE, MISSING, UNREAD, PROVEN)
KINDS = ("check", "freshness", "readiness", "lineage", "retention", "document")
DOCUMENT = "document"
PASS = "pass"  # noqa: S105 - an outcome word, not a credential
FAIL = "fail"
#: The measure keys (``revisions``, ``milestones``, ``deliveries``) are validated by :mod:`bricksmith.quality.measures`.
_KEYS = frozenset({"dimensions", "evidence", "deadlines", "ledger", "revisions", "milestones", "deliveries"})
_EVIDENCE_KEYS = frozenset({"id", "dimension", "kind", "ref", "dataset", "max_age_days"})
_TABLE = "[portal.quality]"


@dataclass(frozen=True)
class Evidence:
    """One thing that serves a dimension: its kind, what it refers to and how old a pass may be."""

    id: str
    dimension: str
    kind: str
    ref: str
    dataset: str = ""
    max_age_days: int | None = None


@dataclass(frozen=True)
class Declaration:
    """The declared dimensions, their evidence, the per-dataset deadlines and the ledger file."""

    dimensions: tuple[str, ...]
    evidence: tuple[Evidence, ...] = ()
    deadlines: Mapping[str, dt.date] = field(default_factory=dict)
    ledger: str = ""


@dataclass(frozen=True)
class Observation:
    """What a probe saw of one evidence: the outcome (``pass``, ``fail`` or ``unread``), when and where it came from."""

    status: str
    at: dt.date | None = None
    source: str = ""
    note: str = ""  #: what else the probe knows: why an ``unread`` outcome is unread, or what a ``fail`` left unread


@dataclass(frozen=True)
class EvidenceState:
    """One evidence with its evaluated state, the observation behind it and whether a deadline has passed."""

    evidence: Evidence
    state: str
    observed: dt.date | None = None
    source: str = ""
    overdue: bool = False
    reason: str = ""

    @property
    def gap(self) -> bool:
        """Return whether this evidence is known not to be proven."""
        return self.state not in (PROVEN, UNREAD)

    def payload(self) -> dict[str, Any]:
        """Return the evidence state as JSON-able fields."""
        e = self.evidence
        return {
            "id": e.id, "dimension": e.dimension, "kind": e.kind, "ref": e.ref, "dataset": e.dataset,
            "max_age_days": e.max_age_days, "state": self.state,
            "observed": self.observed.isoformat() if self.observed else None, "source": self.source,
            "overdue": self.overdue, "reason": self.reason,
        }  # fmt: skip


@dataclass(frozen=True)
class DimensionState:
    """One dimension: its state, every evidence that serves it and the evidence that is a gap."""

    name: str
    state: str
    evidence: tuple[EvidenceState, ...] = ()

    @property
    def gaps(self) -> tuple[EvidenceState, ...]:
        """Return the evidence that is known not to be proven."""
        return tuple(e for e in self.evidence if e.gap)

    def payload(self) -> dict[str, Any]:
        """Return the dimension as JSON-able fields."""
        return {"name": self.name, "state": self.state, "evidence": [e.payload() for e in self.evidence]}


def _fail(message: str) -> ConfigError:
    return ConfigError(f"{_TABLE}: {message}")


def _text(row: Mapping[str, Any], key: str, where: str, *, required: bool = True) -> str:
    value = row.get(key, "")
    if not isinstance(value, str) or (required and not value.strip()):
        raise _fail(f"{where} {key} must be a non-empty string")
    return value.strip()


def _date(value: object, where: str) -> dt.date:
    if isinstance(value, dt.datetime) and (found := day_of(value)) is not None:
        return found
    if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        return value
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        raise _fail(f"{where} must be a YYYY-MM-DD date") from None


def _evidence(row: object, index: int, dimensions: tuple[str, ...]) -> Evidence:
    where = f"evidence #{index}"
    if not isinstance(row, dict):
        raise _fail(f"{where} must be a table")
    unknown = sorted(set(row) - _EVIDENCE_KEYS)
    if unknown:
        raise _fail(f"{where} has unknown keys: {', '.join(unknown)} (known: {', '.join(sorted(_EVIDENCE_KEYS))})")
    dimension = _text(row, "dimension", where)
    if dimension not in dimensions:
        raise _fail(f"{where} names an undeclared dimension: write one of the dimensions list")
    kind = _text(row, "kind", where)
    if kind not in KINDS:
        raise _fail(f"{where} kind must be one of {', '.join(KINDS)}")
    ref = _text(row, "ref", where)
    age = row.get("max_age_days")
    if age is not None and (not isinstance(age, int) or isinstance(age, bool) or age < 0):
        raise _fail(f"{where} max_age_days must be a whole number of days, zero or more")
    return Evidence(
        id=_text(row, "id", where) if "id" in row else f"{dimension}:{kind}:{ref}",
        dimension=dimension,
        kind=kind,
        ref=ref,
        dataset=_text(row, "dataset", where, required=False),
        max_age_days=age,
    )


def parse(table: Mapping[str, Any]) -> Declaration:
    """Validate the ``[portal.quality]`` table and return the declaration; raise :class:`ConfigError` otherwise."""
    unknown = sorted(set(table) - _KEYS)
    if unknown:
        raise _fail(f"unknown keys: {', '.join(unknown)} (known: {', '.join(sorted(_KEYS))})")
    raw = table.get("dimensions")
    if not isinstance(raw, list) or not raw or not all(isinstance(d, str) and d.strip() for d in raw):
        raise _fail("dimensions must be a non-empty list of names")
    dimensions = tuple(d.strip() for d in raw)
    if len(set(dimensions)) != len(dimensions):
        raise _fail("dimensions must not repeat a name")
    rows = table.get("evidence", [])
    if not isinstance(rows, list):
        raise _fail("evidence must be an array of tables")
    evidence = tuple(_evidence(row, n, dimensions) for n, row in enumerate(rows, 1))
    ids = [e.id for e in evidence]
    repeated = [f"#{n}" for n, i in enumerate(ids, 1) if ids.count(i) > 1]
    if repeated:
        raise _fail(f"evidence ids must be unique, repeated: evidence {', '.join(repeated)}")
    deadlines = table.get("deadlines", {})
    if not isinstance(deadlines, dict):
        raise _fail("deadlines must be a table of dataset = YYYY-MM-DD")
    ledger = table.get("ledger", "")
    if not isinstance(ledger, str):
        raise _fail("ledger must be a file path")
    return Declaration(
        dimensions, evidence, {str(k): _date(v, f"deadline of {k}") for k, v in deadlines.items()}, ledger.strip()
    )


def _judge(item: Evidence, seen: Observation | None, today: dt.date, deadlines: Mapping[str, dt.date]) -> EvidenceState:
    if seen is None:
        state, reason = MISSING, "no outcome recorded"
    elif seen.status == UNREAD:
        state, reason = UNREAD, seen.note or "the outcomes ledger could not be read"
    elif seen.status == FAIL:
        state = FAILING
        reason = (
            f"the last outcome that was read is a failure; {seen.note}"
            if seen.note
            else "the last outcome is a failure"
        )
    elif seen.status != PASS:
        state, reason = MISSING, f"unreadable outcome {seen.status!r}"
    elif item.max_age_days is not None and (seen.at is None or (today - seen.at).days > item.max_age_days):
        state, reason = STALE, f"the last pass is older than {item.max_age_days} days"
    else:
        state, reason = PROVEN, ""
    deadline = deadlines.get(item.dataset) if item.dataset else None
    overdue = state not in (PROVEN, UNREAD) and deadline is not None and today > deadline
    return EvidenceState(
        item, state, seen.at if seen else None, seen.source if seen else "", overdue,
        (f"{reason}; deadline {deadline} passed" if overdue else reason),
    )  # fmt: skip


def evaluate(
    declaration: Declaration, observe: Callable[[Evidence], Observation | None], today: dt.date | None = None
) -> list[DimensionState]:
    """Return one :class:`DimensionState` per declared dimension, in declaration order.

    ``today`` is the day deadlines and ages are judged against; without one it is the local day of this process.
    """
    day = today or local_today()
    judged = [_judge(e, observe(e), day, declaration.deadlines) for e in declaration.evidence]
    rows: list[DimensionState] = []
    for name in declaration.dimensions:
        mine = tuple(j for j in judged if j.evidence.dimension == name)
        state = next((s for s in STATES if any(j.state == s for j in mine)), UNCOVERED)
        rows.append(DimensionState(name, state, mine))
    return rows


def _row_day(value: object) -> dt.date:
    """Return the day of a ledger row's ``at``, a date or an instant; raise :class:`ValueError` otherwise."""
    found = day_of(dt.datetime.fromisoformat(str(value)))
    if found is None:
        raise ValueError("no calendar day here holds the instant")
    return found


def _read_ledger(path: Path) -> tuple[dict[str, Observation], int]:
    """Return the ledger's last outcome per ``ref`` and how many of its rows cannot be read.

    A row is read when it has a ``ref``, a ``status`` of ``pass`` or ``fail`` and, if it has an ``at``, a date or an
    instant there. A row of a ``ref`` that cannot be read may be its newest outcome: a failure that was read is kept,
    with a note of those rows, and anything else (a pass, or no outcome) becomes ``unread``. A file that cannot be read
    as a JSON list has no outcomes and no rows.
    """
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, 0
    found: dict[str, Observation] = {}
    bad: dict[str, int] = {}
    unreadable = 0
    for row in rows if isinstance(rows, list) else []:
        ref = row.get("ref") if isinstance(row, dict) else None
        if not isinstance(ref, str) or not ref:
            unreadable += 1
            continue
        status, at = row.get("status"), None
        try:
            at = None if row.get("at") in (None, "") else _row_day(row["at"])
        except ValueError:
            status = None
        if status not in (PASS, FAIL):
            unreadable += 1
            bad[ref] = bad.get(ref, 0) + 1
            continue
        previous = found.get(ref)
        if previous is None or (at or dt.date.min) >= (previous.at or dt.date.min):
            found[ref] = Observation(status, at, path.name)
    for ref, count in bad.items():
        note = f"{count} {'row' if count == 1 else 'rows'} of the outcomes ledger for it could not be read"
        previous = found.get(ref)
        if previous is not None and previous.status == FAIL:
            found[ref] = Observation(FAIL, previous.at, path.name, note)
        else:
            found[ref] = Observation(UNREAD, source=path.name, note=note)
    return found, unreadable


@dataclass(frozen=True)
class LedgerProbe:
    """The default probe over one reading of the ledger; ``unreadable`` counts its rows that could not be read."""

    root: Path
    ledger: Mapping[str, Observation]
    unreadable: int = 0

    def __call__(self, item: Evidence) -> Observation | None:
        """Return the outcome of ``item``: the ledger's by ``ref``, or the file's existence for a ``document``."""
        if item.kind != DOCUMENT:
            return self.ledger.get(item.ref)
        path = _inside(self.root, item.ref)
        if path is None or not path.is_file():
            return None
        written = dt.datetime.fromtimestamp(path.stat().st_mtime, dt.UTC).astimezone().date()
        return Observation(PASS, written, item.ref)


def _inside(root: Path, ref: str) -> Path | None:
    path = (root / ref).resolve()
    return path if path.is_relative_to(root) else None


def ledger_probe(declaration: Declaration, project: Path) -> LedgerProbe:
    """Return the default probe: ledger outcomes by ``ref``, and file existence for a ``document``.

    The ledger path and a document ``ref`` resolve under ``project`` and never outside it.
    """
    root = project.resolve()
    ledger_path = _inside(root, declaration.ledger) if declaration.ledger else None
    ledger, unreadable = _read_ledger(ledger_path) if ledger_path else ({}, 0)
    return LedgerProbe(root, ledger, unreadable)


def gap_text(dimension: str, gap: EvidenceState | None) -> tuple[str, str]:
    """Return the ``(title, problem)`` of the spec that closes a gap (the whole dimension when ``gap`` is ``None``)."""
    if gap is None:
        problem = (
            f"The quality dimension `{dimension}` has no declared evidence.\n\n"
            "Declare the check, rule, lineage, retention policy or document that serves it."
        )
        return f"Cover the {dimension} quality dimension", problem
    e = gap.evidence
    lines = [
        f"The `{dimension}` quality dimension is not proven: {e.kind} evidence `{e.ref}` is {gap.state}.",
        "",
        f"Evidence: `{e.id}`" + (f" on dataset `{e.dataset}`" if e.dataset else "") + ".",
    ]
    if gap.reason:
        lines += ["", f"Reason: {gap.reason}."]
    lines += ["", "Make the evidence prove the dimension, or change the declaration with a recorded reason."]
    return f"Close the {dimension} gap: {e.ref}", "\n".join(lines)


__all__ = [
    "DOCUMENT", "FAILING", "KINDS", "MISSING", "PROVEN", "STALE", "STATES", "UNCOVERED", "UNREAD",
    "Declaration", "DimensionState", "Evidence", "EvidenceState", "LedgerProbe", "Observation", "evaluate",
    "gap_text", "ledger_probe", "parse",
]  # fmt: skip

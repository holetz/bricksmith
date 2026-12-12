"""The reviewed plan: plain, serializable records that load without any task runtime."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from datetime import date
from typing import TYPE_CHECKING, Any

from bricksmith.errors import AuthorizationError, PlanError
from bricksmith.params import Period

if TYPE_CHECKING:
    from collections.abc import Mapping

PLAN_VERSION = 1
RUN = "run"
SKIP = "skip"
ERROR = "error"
WARNING = "warning"


@dataclass(frozen=True)
class Selection:
    """The inputs that make a plan reproducible; re-planning with them must give the same plan.

    ``period`` is the reference date given for the run (ISO, normalised per task, lag not applied);
    ``today`` is the date a plan without one resolved its period tasks from (lag applied);
    ``period_exact`` (one step of a range) skips a period task whose period does not end on ``period``;
    ``fallback`` pairs each logical output a read fell back for with the read level chosen for it
    (``""`` when no level had the table).
    ``done`` lists the tasks a previous run finished; ``task_id@period`` marks one period of a period task done.
    ``present`` lists the ``task_id@period`` pairs skipped because the period already had rows;
    ``batch`` lists the period ends (ISO) a batch plan holds, in order, and then ``period`` stays empty.
    ``segments`` pairs each segment dimension with the values a segment rerun rebuilds (empty: the whole period).
    ``staging`` is the staging rule of a staged run as sorted ``(key, value)`` pairs (empty: not staged); see
    :mod:`bricksmith.staging`.
    """

    roots: tuple[str, ...] = ()
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    upstream: bool = True
    downstream: bool = False
    include_static: bool = False
    partial: bool = False
    done: tuple[str, ...] = ()
    period: str = ""
    today: str = ""
    period_exact: bool = False
    fallback: tuple[tuple[str, str], ...] = ()
    present: tuple[str, ...] = ()
    batch: tuple[str, ...] = ()
    segments: tuple[tuple[str, tuple[str, ...]], ...] = ()
    staging: tuple[tuple[str, str], ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form; the period, fallback, segment and staging fields appear only when set."""
        dates = {k: v for k, v in (("period", self.period), ("today", self.today)) if v}
        exact = {"period_exact": True} if self.period_exact else {}
        fallback = {"fallback": dict(self.fallback)} if self.fallback else {}
        present = {"present": list(self.present)} if self.present else {}
        batch = {"batch": list(self.batch)} if self.batch else {}
        segments = {"segments": segments_dict(self.segments)} if self.segments else {}
        staging = {"staging": dict(self.staging)} if self.staging else {}
        return {
            **dates,
            **segments,
            **staging,
            **exact,
            **fallback,
            **present,
            **batch,
            "done": list(self.done),
            "downstream": self.downstream,
            "exclude": list(self.exclude),
            "include": list(self.include),
            "include_static": self.include_static,
            "partial": self.partial,
            "roots": list(self.roots),
            "upstream": self.upstream,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Selection:
        """Rebuild a selection from :meth:`to_dict` output."""
        return cls(
            roots=tuple(data["roots"]),
            include=tuple(data["include"]),
            exclude=tuple(data["exclude"]),
            upstream=bool(data["upstream"]),
            downstream=bool(data["downstream"]),
            include_static=bool(data["include_static"]),
            partial=bool(data["partial"]),
            done=tuple(data["done"]),
            period=str(data.get("period", "")),
            today=str(data.get("today", "")),
            period_exact=bool(data.get("period_exact", False)),
            fallback=tuple(sorted(dict(data.get("fallback") or {}).items())),
            present=tuple(data.get("present", ())),
            batch=tuple(data.get("batch", ())),
            segments=segments_tuple(data.get("segments")),
            staging=tuple(sorted((str(k), str(v)) for k, v in dict(data.get("staging") or {}).items())),
        )


def segments_tuple(data: Mapping[str, Any] | None) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Return ``{dimension: [values]}`` as sorted ``(dimension, values)`` pairs (empty for ``None``)."""
    return tuple((str(k), tuple(str(v) for v in values)) for k, values in sorted((data or {}).items()))


def segments_dict(pairs: tuple[tuple[str, tuple[str, ...]], ...]) -> dict[str, list[str]]:
    """Return ``(dimension, values)`` pairs as the serializable ``{dimension: [values]}``."""
    return {k: list(values) for k, values in pairs}


@dataclass(frozen=True)
class Target:
    """One physical object a task writes and the operations it declares on it.

    In a staged run ``physical`` is the staging name and ``staged_from`` the consumed name it stands for.
    """

    name: str
    physical: str
    operations: tuple[str, ...]
    protected: bool = False
    options: Mapping[str, object] = field(default_factory=dict)
    staged_from: str = ""

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form; ``options`` and ``staged_from`` appear only when present."""
        data: dict[str, object] = {
            "name": self.name,
            "operations": list(self.operations),
            "physical": self.physical,
            "protected": self.protected,
        }
        if self.options:
            data["options"] = dict(self.options)
        if self.staged_from:
            data["staged_from"] = self.staged_from
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Target:
        """Rebuild a target from :meth:`to_dict` output."""
        return cls(
            data["name"],
            data["physical"],
            tuple(data["operations"]),
            bool(data["protected"]),
            dict(data.get("options") or {}),
            str(data.get("staged_from", "")),
        )


@dataclass(frozen=True)
class ReadBinding:
    """A read a task may perform: the reference used in code and the physical object behind it.

    ``level`` names the deploy target the read was bound to when the read fallback decided it.
    ``staged_from`` is the consumed name of a read a staged run rebound to the staging table of its producer.
    """

    reference: str
    kind: str
    physical: str
    level: str = ""
    staged_from: str = ""

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form; ``level`` and ``staged_from`` appear only when set."""
        level = {"level": self.level} if self.level else {}
        staged = {"staged_from": self.staged_from} if self.staged_from else {}
        return {**level, **staged, "kind": self.kind, "physical": self.physical, "reference": self.reference}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ReadBinding:
        """Rebuild a binding from :meth:`to_dict` output."""
        return cls(
            data["reference"],
            data["kind"],
            data["physical"],
            str(data.get("level", "")),
            str(data.get("staged_from", "")),
        )


@dataclass(frozen=True)
class PlanEntry:
    """One task in the plan with its action (``run`` or ``skip``) and the reason for it."""

    task_id: str
    action: str
    reason: str
    selected_by: str
    kind: str
    path: str
    cls: str
    variant: Mapping[str, object] = field(default_factory=dict)
    depends_on: tuple[str, ...] = ()
    reads: tuple[ReadBinding, ...] = ()
    targets: tuple[Target, ...] = ()
    sinks: tuple[str, ...] = ()
    ops: Mapping[str, object] = field(default_factory=dict)
    period: Period | None = None
    segments: tuple[tuple[str, tuple[str, ...]], ...] = ()
    slice_mode: str = ""

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form; ``sinks``, ``ops``, ``period``, ``segments`` and ``slice_mode`` when set."""
        extra: dict[str, object] = {"sinks": list(self.sinks)} if self.sinks else {}
        if self.slice_mode:
            extra["slice_mode"] = self.slice_mode
        if self.segments:
            extra["segments"] = segments_dict(self.segments)
        if self.ops:
            extra["ops"] = dict(self.ops)
        if self.period is not None:
            extra["period"] = self.period.to_dict()
        return {
            **extra,
            "action": self.action,
            "cls": self.cls,
            "depends_on": list(self.depends_on),
            "kind": self.kind,
            "path": self.path,
            "reads": [item.to_dict() for item in self.reads],
            "reason": self.reason,
            "selected_by": self.selected_by,
            "targets": [item.to_dict() for item in self.targets],
            "task_id": self.task_id,
            "variant": dict(self.variant),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PlanEntry:
        """Rebuild an entry from :meth:`to_dict` output."""
        return cls(
            task_id=data["task_id"],
            action=data["action"],
            reason=data["reason"],
            selected_by=data["selected_by"],
            kind=data["kind"],
            path=data["path"],
            cls=data["cls"],
            variant=dict(data["variant"]),
            depends_on=tuple(data["depends_on"]),
            reads=tuple(ReadBinding.from_dict(item) for item in data["reads"]),
            targets=tuple(Target.from_dict(item) for item in data["targets"]),
            sinks=tuple(data.get("sinks", ())),
            ops=dict(data.get("ops") or {}),
            period=_period(data.get("period")),
            segments=segments_tuple(data.get("segments")),
            slice_mode=str(data.get("slice_mode", "")),
        )


def _period(data: Mapping[str, str] | None) -> Period | None:
    if data is None:
        return None
    return Period(data["type"], date.fromisoformat(data["start"]), date.fromisoformat(data["end"]))


@dataclass(frozen=True)
class Issue:
    """A finding about the plan; an ``error`` means the plan can be reviewed but never applied."""

    code: str
    severity: str
    message: str
    subject: str = ""

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {"code": self.code, "message": self.message, "severity": self.severity, "subject": self.subject}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Issue:
        """Rebuild an issue from :meth:`to_dict` output."""
        return cls(data["code"], data["severity"], data["message"], data["subject"])


@dataclass(frozen=True)
class Authorization:
    """Permission to apply ``operations`` to one explicit physical object of the reviewed plan."""

    object: str
    operations: tuple[str, ...]


@dataclass(frozen=True)
class Plan:
    """What would run, in which order and with which effects; reviewed before it is applied."""

    selection: Selection
    graph_fingerprint: str
    entries: tuple[PlanEntry, ...] = ()
    issues: tuple[Issue, ...] = ()
    grants: tuple[Authorization, ...] = ()
    granted_for: str = ""

    @property
    def errors(self) -> tuple[Issue, ...]:
        """Return the issues that forbid applying the plan."""
        return tuple(item for item in self.issues if item.severity == ERROR)

    @property
    def to_run(self) -> tuple[PlanEntry, ...]:
        """Return the entries that execute, in plan order."""
        return tuple(item for item in self.entries if item.action == RUN)

    def entry(self, task_id: str) -> PlanEntry:
        """Return the entry of ``task_id``."""
        for item in self.entries:
            if item.task_id == task_id:
                return item
        msg = f"no task {task_id!r} in the plan"
        raise PlanError(msg)

    def _content(self) -> dict[str, object]:
        return {
            "entries": [item.to_dict() for item in self.entries],
            "graph_fingerprint": self.graph_fingerprint,
            "issues": [item.to_dict() for item in self.issues],
            "selection": self.selection.to_dict(),
            "version": PLAN_VERSION,
        }

    @property
    def fingerprint(self) -> str:
        """Return a content hash that ignores authorizations, which are added during review."""
        text = json.dumps(self._content(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode()).hexdigest()

    def authorize(self, *grants: Authorization) -> Plan:
        """Return a copy that carries ``grants``, each naming a physical object and operations of this plan.

        A grant never reaches beyond the objects it names: upstream targets need their own grants.
        """
        known = {t.physical: t for e in self.to_run for t in e.targets}
        for grant in grants:
            target = known.get(grant.object)
            if target is None:
                msg = f"{grant.object!r} is not a target of a task that runs in this plan"
                raise AuthorizationError(msg)
            extra = set(grant.operations) - set(target.operations)
            if extra or not grant.operations:
                msg = f"operations {sorted(extra) or '[]'} are not declared for {grant.object!r}"
                raise AuthorizationError(msg)
        merged = {(g.object, op) for g in (*self.grants, *grants) for op in g.operations}
        collapsed: dict[str, list[str]] = {}
        for physical, operation in sorted(merged):
            collapsed.setdefault(physical, []).append(operation)
        return replace(
            self,
            grants=tuple(Authorization(k, tuple(v)) for k, v in collapsed.items()),
            granted_for=self.fingerprint,
        )

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form, including the fingerprint and the authorizations."""
        return {
            **self._content(),
            "authorizations": {
                "grants": [{"object": g.object, "operations": list(g.operations)} for g in self.grants],
                "plan": self.granted_for,
            },
            "fingerprint": self.fingerprint,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Plan:
        """Rebuild a plan, rejecting an unknown version or content that does not match its fingerprint."""
        if data.get("version") != PLAN_VERSION:
            msg = f"unsupported plan version {data.get('version')!r}; expected {PLAN_VERSION}"
            raise PlanError(msg)
        try:
            auth = data.get("authorizations", {"grants": [], "plan": ""})
            plan = cls(
                selection=Selection.from_dict(data["selection"]),
                graph_fingerprint=data["graph_fingerprint"],
                entries=tuple(PlanEntry.from_dict(item) for item in data["entries"]),
                issues=tuple(Issue.from_dict(item) for item in data["issues"]),
                grants=tuple(Authorization(g["object"], tuple(g["operations"])) for g in auth["grants"]),
                granted_for=auth["plan"],
            )
        except KeyError as error:
            msg = f"the plan is malformed: missing field {error.args[0]!r}"
            raise PlanError(msg) from None
        except (TypeError, ValueError, AttributeError) as error:
            msg = f"the plan is malformed: {type(error).__name__}: {error}"
            raise PlanError(msg) from None
        if "fingerprint" in data and data["fingerprint"] != plan.fingerprint:
            msg = "the plan content does not match its fingerprint; it was edited after review"
            raise PlanError(msg)
        return plan

    def to_json(self) -> str:
        """Return sorted, indented JSON that is identical for identical plans."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"

    @classmethod
    def from_json(cls, text: str) -> Plan:
        """Rebuild a plan from :meth:`to_json` output."""
        try:
            data = json.loads(text)
        except json.JSONDecodeError as error:
            msg = f"the plan is not valid JSON: {error}"
            raise PlanError(msg) from None
        if not isinstance(data, dict):
            msg = "the plan must be a JSON object"
            raise PlanError(msg)
        return cls.from_dict(data)  # pyright: ignore[reportUnknownArgumentType]

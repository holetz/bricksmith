"""A metadata-only preflight of a plan before its queue opens: declared output schemas and external connections.

:func:`preflight_plan` looks at the entries a plan runs (skipped entries are ignored) and reads only metadata:

- each target that declares a schema (``options["schema"]``) is compared with the existing table through a
  :class:`~bricksmith.runner.validate.SchemaReader`; a table that does not exist yet passes. Missing columns, columns
  of another type and columns the declaration lacks are findings, except the columns a table strategy generates
  (for example the validity columns of an SCD2 table);
- each external read is mapped to a connection by a :class:`ConnectionAccess`, and each connection is checked once
  for the run identity; a connection the identity cannot use is a finding naming the identity and the cause.

No task class is imported and no ``build`` runs. A side with something to check but no reader is reported as
not checked, never as passed. :class:`QueuePreflight` is what :func:`bricksmith.runner.queue.freeze_plan` runs before
it writes a new queue; a finding raises :class:`QueuePreflightError`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from bricksmith.errors import ValidationError
from bricksmith.plan.model import RUN
from bricksmith.tasks.declaration import EXTERNAL
from bricksmith.tasks.tables import Table, column_types, schema_problems

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from bricksmith.plan import Plan, PlanEntry
    from bricksmith.plan.model import Target
    from bricksmith.runner.validate import SchemaReader

SCHEMA = "schema"
CONNECTION = "connection"


@dataclass(frozen=True)
class Access:
    """Whether the run identity may use one connection, who that identity is and why not."""

    allowed: bool
    identity: str
    cause: str = ""


class ConnectionAccess(Protocol):
    """Maps an external read to the connection behind it and checks the run identity on that connection."""

    def connection_for(self, physical: str) -> str | None:
        """Return the connection the external read ``physical`` goes through, or ``None`` when it uses none."""
        ...

    def check(self, connection: str) -> Access:
        """Return whether the run identity may use ``connection``; reads grants, never changes them."""
        ...


@dataclass(frozen=True)
class PreflightFinding:
    """One reason the queue may not open: the task, the kind (schema or connection), its subject and the cause."""

    task_id: str
    kind: str
    subject: str
    cause: str

    def to_dict(self) -> dict[str, str]:
        """Return the JSON form."""
        return {"task_id": self.task_id, "kind": self.kind, "subject": self.subject, "cause": self.cause}

    def line(self) -> str:
        """Return the one-line text form."""
        return f"{self.task_id}  {self.kind}  {self.subject}  {self.cause}"


@dataclass(frozen=True)
class PreflightReport:
    """The findings of one preflight and the sides it could not check (``schema``, ``connection``)."""

    findings: tuple[PreflightFinding, ...] = ()
    not_checked: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        """Return whether nothing refuses the open; a side not checked is reported, not passed."""
        return not self.findings

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {
            "ok": self.ok,
            "findings": [finding.to_dict() for finding in self.findings],
            "not_checked": list(self.not_checked),
        }

    def lines(self) -> list[str]:
        """Return one line per finding and per side not checked, or ``ok``."""
        lines = [finding.line() for finding in self.findings]
        lines += [f"not-checked  {side}: no {_READERS[side]} was given" for side in self.not_checked]
        return lines or ["ok"]


_READERS = {SCHEMA: "live schema reader", CONNECTION: "connection access"}


class QueuePreflightError(ValidationError):
    """A plan failed its preflight; ``report`` holds every finding."""

    def __init__(self, report: PreflightReport) -> None:
        """Keep ``report`` and list its findings in the message."""
        self.report = report
        lines = "; ".join(finding.line() for finding in report.findings)
        super().__init__(f"the queue does not open: {len(report.findings)} preflight finding(s): {lines}")


@dataclass(frozen=True)
class QueuePreflight:
    """The readers a preflight uses: the live schema reader and the connection access (either may be absent)."""

    reader: SchemaReader | None = None
    access: ConnectionAccess | None = None

    def run(self, plan: Plan) -> PreflightReport:
        """Return the preflight report of ``plan``."""
        return preflight_plan(plan, reader=self.reader, access=self.access)

    def require(self, plan: Plan) -> PreflightReport:
        """Return the report of ``plan``, or raise :class:`QueuePreflightError` when it has findings."""
        report = self.run(plan)
        if not report.ok:
            raise QueuePreflightError(report)
        return report


def preflight_plan(
    plan: Plan, *, reader: SchemaReader | None = None, access: ConnectionAccess | None = None
) -> PreflightReport:
    """Check the entries ``plan`` runs against live metadata only; return the findings in plan order."""
    runs = [entry for entry in plan.entries if entry.action == RUN]
    findings: list[PreflightFinding] = []
    not_checked: list[str] = []
    declared = [(entry, target) for entry in runs for target in entry.targets if column_types(target.options)]
    if declared and reader is None:
        not_checked.append(SCHEMA)
    elif reader is not None:
        findings += [finding for entry, target in declared for finding in _schema(entry, target, reader)]
    externals = [(entry, read.physical) for entry in runs for read in entry.reads if read.kind == EXTERNAL]
    if externals and access is None:
        not_checked.append(CONNECTION)
    elif access is not None:
        findings += _connections(externals, access)
    return PreflightReport(tuple(findings), tuple(not_checked))


def _schema(entry: PlanEntry, target: Target, reader: SchemaReader) -> Iterator[PreflightFinding]:
    live = reader.columns(target.physical)
    if live is None:
        return
    generated = _generated(target.options)
    found = {name: kind for name, kind in live.items() if name not in generated}
    for problem in schema_problems(column_types(target.options), found, found_label="table"):
        yield PreflightFinding(entry.task_id, SCHEMA, target.physical, problem)


def _generated(options: Mapping[str, object]) -> set[str]:
    """Return the column names a table strategy generates, as the options name them."""
    return {str(options[item]) for item in _generated_fields() if options.get(item)}


def _generated_fields() -> set[str]:
    fields: set[str] = set()
    pending: list[type[Table]] = [Table]
    while pending:
        cls = pending.pop()
        fields.update(cls.generated_fields)
        pending.extend(cls.__subclasses__())
    return fields


def _connections(externals: list[tuple[PlanEntry, str]], access: ConnectionAccess) -> list[PreflightFinding]:
    checked: dict[str, Access] = {}
    findings: list[PreflightFinding] = []
    for entry, physical in externals:
        connection = access.connection_for(physical)
        if connection is None:
            continue
        if connection not in checked:
            checked[connection] = access.check(connection)
        result = checked[connection]
        if not result.allowed:
            cause = f"{result.identity} cannot use connection {connection} (read {physical}): {result.cause}"
            findings.append(PreflightFinding(entry.task_id, CONNECTION, connection, cause))
    return findings

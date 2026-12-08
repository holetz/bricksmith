"""The sensitive-column barrier: every source of a report is checked against the registry's classification."""

from __future__ import annotations

import datetime as dt
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from bricksmith.errors import ValidationError
from bricksmith.registry.model import UNCLASSIFIED
from bricksmith.reports.model import Chart, Table

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from bricksmith.registry.model import Registry
    from bricksmith.reports.model import Report

DEFAULT_SENSITIVE_LEVELS = ("confidential", "restricted")
UNBOUND = "-"
_DECISION_KEYS = ("source", "reason", "author", "expires")


@dataclass(frozen=True)
class Finding:
    """One refused source or row: ``rule`` (``report.<sensitive|unclassified|unregistered|unbound|shape>``) and why."""

    rule: str
    subject: str
    source: str
    message: str


@dataclass(frozen=True)
class Decision:
    """A recorded release of one source until ``expires`` (inclusive)."""

    source: str
    reason: str
    author: str
    expires: str

    @property
    def deadline(self) -> dt.date:
        """The last day the decision is valid."""
        return dt.date.fromisoformat(self.expires)


class ReportRefused(ValidationError):  # noqa: N818 - the refusal is the barrier working, named for what it says
    """The barrier refused the report; nothing was rendered or written."""

    code = "report_refused"

    def __init__(self, findings: Iterable[Finding]) -> None:
        """Keep the refused findings and join them into the message."""
        self.findings = tuple(findings)
        super().__init__("; ".join(f"{item.rule}: {item.subject}: {item.message}" for item in self.findings))


def _fail(message: str) -> NoReturn:
    raise ValidationError(message)


def parse_decisions(data: dict[str, Any], source: str = "decisions") -> tuple[Decision, ...]:
    """Build decisions from parsed TOML; unknown keys, empty fields and bad dates fail."""
    unknown = sorted(set(data) - {"decision"})
    if unknown:
        _fail(f"{source}: unknown keys {unknown}")
    decisions: list[Decision] = []
    for index, entry in enumerate(data.get("decision", []), start=1):
        where = f"{source}: decision #{index}"
        extra = sorted(set(entry) - set(_DECISION_KEYS))
        if extra:
            _fail(f"{where}: unknown keys {extra}")
        values: dict[str, str] = {}
        for key in _DECISION_KEYS:
            value = entry.get(key)
            if not isinstance(value, str) or not value.strip():
                _fail(f"{where}: needs a non-empty string '{key}'")
            values[key] = value.strip()
        try:
            dt.date.fromisoformat(values["expires"])
        except ValueError:
            _fail(f"{where}: invalid date '{values['expires']}' in 'expires' (YYYY-MM-DD)")
        decisions.append(Decision(**values))
    return tuple(decisions)


def load_decisions(path: Path | str) -> tuple[Decision, ...]:
    """Read a TOML file of ``[[decision]]`` entries."""
    target = Path(path)
    try:
        data = tomllib.loads(target.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        _fail(f"{target}: cannot read decisions ({error})")
    return parse_decisions(data, str(target))


def _subjects(report: Report) -> Iterator[tuple[str, tuple[str, ...]]]:
    for block in report.blocks:
        if isinstance(block, Table):
            for column in block.columns:
                yield f"{block.title} / {column.name}", column.sources
        elif isinstance(block, Chart):
            yield f"{block.title} / labels", block.label_sources
            for series in block.series:
                yield f"{block.title} / {series.name}", series.sources


def _split(source: str) -> tuple[str, str]:
    table, _, column = source.rpartition(".")
    return table, column


def _refusal(source: str, registry: Registry, levels: tuple[str, ...]) -> tuple[str, str] | None:
    table, column = _split(source)
    spec = registry.resolve(table, column) if table and column else None
    if spec is None:
        return "report.unregistered", f"'{source}' is not a registry column"
    if spec.sensitivity in levels:
        return "report.sensitive", f"'{source}' is classified '{spec.sensitivity}'"
    if spec.sensitivity == UNCLASSIFIED:
        return "report.unclassified", f"'{source}' has no sensitivity classification"
    return None


def unknown_block_finding(block: object) -> Finding:
    """Return the refusal for a block that is neither a ``Table`` nor a ``Chart``."""
    title = getattr(block, "title", None)
    name = title if isinstance(title, str) and title else type(block).__name__
    return Finding("report.shape", f"{name} / block", UNBOUND, f"unknown block kind '{type(block).__name__}'")


def check_report(
    report: Report,
    registry: Registry,
    decisions: Iterable[Decision] = (),
    *,
    sensitive_levels: tuple[str, ...] = DEFAULT_SENSITIVE_LEVELS,
    today: dt.date | None = None,
) -> tuple[tuple[Finding, ...], tuple[Decision, ...]]:
    """Return ``(refused, released)``: findings no live decision covers, and the decisions that covered one.

    A source with no classification, or unknown to the registry, is refused as well: the barrier fails closed.
    """
    day = today or dt.datetime.now(dt.UTC).date()
    by_source: dict[str, list[Decision]] = {}
    for decision in decisions:
        by_source.setdefault(decision.source, []).append(decision)
    refused: list[Finding] = []
    released: dict[tuple[str, str], Decision] = {}
    for subject, sources in _subjects(report):
        pending = [(UNBOUND, "report.unbound", "no sources declared")] if not sources else []
        for source in sources:
            refusal = _refusal(source, registry, sensitive_levels)
            if refusal:
                pending.append((source, *refusal))
        for source, rule, message in pending:
            key = subject if source == UNBOUND else source
            live = [item for item in by_source.get(key, []) if item.deadline >= day]
            if live:
                released[(key, live[0].author)] = live[0]
                continue
            expired = [item for item in by_source.get(key, []) if item.deadline < day]
            suffix = f"; decision expired {expired[0].expires}" if expired else ""
            refused.append(Finding(rule, subject, key, message + suffix))
    refused.extend(_shape_findings(report))
    return tuple(refused), tuple(released.values())


def _shape_findings(report: Report) -> Iterator[Finding]:
    """Refuse an unknown block kind and every table row whose width differs from the declared columns.

    No decision releases either: a block the barrier cannot read is never drawn.
    """
    for block in report.blocks:
        if not isinstance(block, Table | Chart):
            yield unknown_block_finding(block)
            continue
        if not isinstance(block, Table):
            continue
        width = len(block.columns)
        for index, row in enumerate(block.rows, start=1):
            if len(row) != width:
                message = f"row has {len(row)} cells for {width} declared columns"
                yield Finding("report.shape", f"{block.title} / row {index}", UNBOUND, message)

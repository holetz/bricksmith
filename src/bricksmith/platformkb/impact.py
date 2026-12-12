"""Match the stored platform records against a project's surface and classify each match.

A match is a case-insensitive whole-phrase hit of an item's ``terms`` in a record's title, categories or excerpt. The
rule is simple on purpose and over-reports; triage is how a false hit is closed, once. One finding is made per
``(record, item)`` pair, with the first class of this table that applies:

========== ================ ================================================================
Code       Class            Rule (severity)
========== ================ ================================================================
``PK001``  ``deprecation``  "deprecat", "end of support", "end of life", "will be removed",
                            "retire" (high)
``PK002``  ``behavior-change``  "behavior change", "breaking", "no longer", "now requires"
                            (high)
``PK003``  ``stage-change`` the record's stage differs from the item's stage (medium)
``PK004``  ``coming``       the record is announced as coming (medium)
``PK005``  ``runtime``      a runtime record newer than every declared runtime (low)
``PK006``  ``mention``      a term hit with none of the above (low)
========== ================ ================================================================
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from bricksmith.platformkb.surface import version_key

if TYPE_CHECKING:
    from collections.abc import Iterable

    from bricksmith.platformkb.model import Record
    from bricksmith.platformkb.surface import SurfaceItem
    from bricksmith.platformkb.triage import TriageEntry

HIGH, MEDIUM, LOW = "high", "medium", "low"
#: How many days back ``platform impact`` and the routine read records by default.
WINDOW_DAYS = 30
DEPRECATION_WORDS = ("deprecat", "end of support", "end of life", "will be removed", "retire")
BEHAVIOR_WORDS = ("behavior change", "breaking", "no longer", "now requires")
#: ``(impact class, code, severity)`` in the order the classes are tried.
CLASSES = (
    ("deprecation", "PK001", HIGH),
    ("behavior-change", "PK002", HIGH),
    ("stage-change", "PK003", MEDIUM),
    ("coming", "PK004", MEDIUM),
    ("runtime", "PK005", LOW),
    ("mention", "PK006", LOW),
)
_BY_NAME = {name: (code, severity) for name, code, severity in CLASSES}
_NEUTRAL_STAGES = ("unspecified", "coming")


@dataclass(frozen=True)
class Finding:
    """One record that touches one item of the surface."""

    impact: str
    record: Record
    item: SurfaceItem

    @property
    def code(self) -> str:
        """Return the ``PK`` code of the impact class."""
        return _BY_NAME[self.impact][0]

    @property
    def severity(self) -> str:
        """Return ``high``, ``medium`` or ``low``."""
        return _BY_NAME[self.impact][1]

    @property
    def pair(self) -> tuple[str, str]:
        """Return the ``(record id, item id)`` triage keys on."""
        return (self.record.id, self.item.id)

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form."""
        return {
            "code": self.code,
            "impact": self.impact,
            "item": self.item.id,
            "published": self.record.published,
            "record": self.record.id,
            "severity": self.severity,
            "stage": self.record.stage,
            "title": self.record.title,
            "url": self.record.url,
            "used_by": list(self.item.used_by),
        }


def _text(record: Record) -> str:
    return " ".join([record.title, *record.categories, record.excerpt]).lower()


def _hits(text: str, term: str) -> bool:
    return re.search(rf"(?<![a-z0-9_]){re.escape(term.lower())}(?![a-z0-9_])", text) is not None


def declared_runtimes(surface: Iterable[SurfaceItem]) -> list[SurfaceItem]:
    """Return the ``runtime`` items of the surface."""
    return [item for item in surface if item.kind == "runtime"]


def newest_runtime(records: Iterable[Record]) -> str | None:
    """Return the newest runtime version any record names, ``None`` when none does."""
    versions = [record.runtime for record in records if record.runtime and version_key(record.runtime)]
    return max(versions, key=version_key) if versions else None


def _class_of(record: Record, item: SurfaceItem, text: str) -> str:
    if any(word in text for word in DEPRECATION_WORDS):
        return "deprecation"
    if any(word in text for word in BEHAVIOR_WORDS):
        return "behavior-change"
    if record.stage not in _NEUTRAL_STAGES and record.stage != item.stage:
        return "stage-change"
    if record.stage == "coming":
        return "coming"
    return "mention"


def classify(records: Iterable[Record], surface: Iterable[SurfaceItem], *, since: str = "") -> list[Finding]:
    """Return the findings of the records published on or after ``since``, newest first, then by code and item."""
    items = list(surface)
    runtimes = declared_runtimes(items)
    newest_declared = max(runtimes, key=lambda item: version_key(item.id.removeprefix("runtime:")), default=None)
    found: list[Finding] = []
    for record in records:
        if record.published < since:
            continue
        text = _text(record)
        found += [
            Finding(_class_of(record, item, text), record, item)
            for item in items
            if any(_hits(text, term) for term in item.terms)
        ]
        if (
            newest_declared is not None
            and record.runtime
            and version_key(record.runtime) > version_key(newest_declared.id.removeprefix("runtime:"))
        ):
            found.append(Finding("runtime", record, newest_declared))
    return sorted(found, key=lambda f: (f.record.published, f.record.id, f.item.id), reverse=True)


@dataclass(frozen=True)
class Report:
    """The findings split by triage, with the runtime facts the feed supports."""

    open: tuple[Finding, ...]
    triaged: tuple[tuple[Finding, TriageEntry], ...]
    declared_runtimes: tuple[str, ...]
    newest_runtime: str | None
    since: str

    @property
    def blocking(self) -> tuple[Finding, ...]:
        """Return the untriaged high findings, which make the command exit 4."""
        return tuple(finding for finding in self.open if finding.severity == HIGH)

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form."""
        return {
            "blocking": len(self.blocking),
            "declared_runtimes": list(self.declared_runtimes),
            "findings": [finding.to_dict() for finding in self.open],
            "newest_runtime": self.newest_runtime,
            "since": self.since,
            "triaged": [{**finding.to_dict(), "triage": entry.to_dict()} for finding, entry in self.triaged],
        }


def build_report(
    records: Iterable[Record],
    surface: Iterable[SurfaceItem],
    triage: dict[tuple[str, str], TriageEntry],
    *,
    since: str = "",
) -> Report:
    """Classify the records and split the findings into open and triaged."""
    stored = list(records)
    items = list(surface)
    findings = classify(stored, items, since=since)
    return Report(
        tuple(f for f in findings if f.pair not in triage),
        tuple((f, triage[f.pair]) for f in findings if f.pair in triage),
        tuple(item.id.removeprefix("runtime:") for item in declared_runtimes(items)),
        newest_runtime(stored),
        since,
    )


def render_text(report: Report) -> str:
    """Return the report as readable text."""
    lines = [
        f"declared runtimes: {', '.join(report.declared_runtimes) or '-'}",
        f"newest runtime seen: {report.newest_runtime or '-'}",
        f"{len(report.open)} open finding(s), {len(report.blocking)} blocking, {len(report.triaged)} triaged"
        + (f", since {report.since}" if report.since else ""),
    ]
    for finding in report.open:
        lines += [
            f"{finding.code} {finding.severity:<6} {finding.impact}: {finding.record.title}",
            f"    record {finding.record.id} ({finding.record.published}); item {finding.item.id}",
            f"    used by {', '.join(finding.item.used_by) or '-'}",
            f"    {finding.record.url}",
        ]
    if report.triaged:
        lines.append("triaged:")
        lines += [
            f"  {entry.decision} {finding.record.id} {finding.item.id}: {entry.note}"
            for finding, entry in report.triaged
        ]
    return "\n".join(lines)

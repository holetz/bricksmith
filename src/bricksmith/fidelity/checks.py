"""Fidelity rules: every requested element maps to one built element, and every built element was requested."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from bricksmith.dashboards.model import Chart, Counter, Dashboard, Filter, Table, Text
from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Iterable

    from bricksmith.dashboards.model import Widget
    from bricksmith.fidelity.sheet import Sheet

UNMAPPED = "fidelity.unmapped"
UNKNOWN_BUILT = "fidelity.unknown_built"
UNREQUESTED = "fidelity.unrequested"
DUPLICATE_REQUESTED = "fidelity.duplicate_requested"
SHARED_BUILT = "fidelity.shared_built"

PASSED = "passed"
FAILED = "failed"


@dataclass(frozen=True)
class Finding:
    """One violation of one rule."""

    rule: str
    subject: str
    message: str

    def to_dict(self) -> dict[str, str]:
        """Return the finding as a plain mapping."""
        return {"rule": self.rule, "subject": self.subject, "message": self.message}


@dataclass(frozen=True)
class FidelityReport:
    """The verdict of one sheet over one dashboard."""

    requested: int
    built: int
    findings: tuple[Finding, ...] = ()

    @property
    def verdict(self) -> str:
        """``passed`` when there is no finding, else ``failed``."""
        return FAILED if self.findings else PASSED

    @property
    def ok(self) -> bool:
        """Tell whether the sheet passed."""
        return not self.findings

    def to_dict(self) -> dict[str, object]:
        """Return the report as a JSON-ready mapping."""
        return {
            "ok": self.ok,
            "verdict": self.verdict,
            "requested": self.requested,
            "built": self.built,
            "findings": [finding.to_dict() for finding in self.findings],
        }

    def to_text(self) -> str:
        """Return a readable summary, one line per finding."""
        lines = [f"{self.verdict}: {self.requested} requested, {self.built} built"]
        lines.extend(f"  {finding.rule}: {finding.message}" for finding in self.findings)
        return "\n".join(lines)


def _widget_name(widget: Widget) -> str:
    if widget.name:
        return widget.name
    if isinstance(widget, Filter):
        return f"{widget.dataset}.{widget.column}"
    if isinstance(widget, Counter | Table | Chart):
        return widget.title
    if isinstance(widget, Text):
        return widget.lines[0] if widget.lines else ""
    return ""


def built_elements(dashboards: Iterable[Dashboard]) -> tuple[str, ...]:
    """Return the id (``page/name``) of every placed widget; an id that repeats is a load error."""
    ids: list[str] = []
    for dashboard in dashboards:
        if not isinstance(dashboard, Dashboard):
            msg = "fidelity: built elements are read from Dashboard values only"
            raise ConfigError(msg)
        ids.extend(f"{page.name}/{_widget_name(place.widget)}" for page in dashboard.pages for place in page.items)
    repeated = sorted({item for item in ids if ids.count(item) > 1})
    if repeated:
        names = ", ".join(repr(item) for item in repeated)
        msg = f"fidelity: built element id(s) {names} appear more than once; set a widget name"
        raise ConfigError(msg)
    return tuple(ids)


def check_sheet(sheet: Sheet, built: Iterable[str]) -> FidelityReport:
    """Check the sheet against the built element ids."""
    built_ids = tuple(built)
    known = set(built_ids)
    findings: list[Finding] = []
    seen_requested: set[str] = set()
    by_built: dict[str, list[str]] = {}
    for entry in sheet.entries:
        if entry.requested in seen_requested:
            findings.append(Finding(DUPLICATE_REQUESTED, entry.requested, f"{entry.requested!r} is listed twice"))
            continue
        seen_requested.add(entry.requested)
        if not entry.built:
            findings.append(
                Finding(UNMAPPED, entry.requested, f"requested element {entry.requested!r} has no built element")
            )
        elif entry.built not in known:
            findings.append(
                Finding(
                    UNKNOWN_BUILT, entry.requested, f"{entry.requested!r} maps to {entry.built!r}, which was not built"
                )
            )
        else:
            by_built.setdefault(entry.built, []).append(entry.requested)
    for target, requests in sorted(by_built.items()):
        if len(requests) > 1:
            findings.append(
                Finding(
                    SHARED_BUILT, target, f"{target!r} is mapped by several requests: {', '.join(sorted(requests))}"
                )
            )
    findings.extend(
        Finding(UNREQUESTED, item, f"built element {item!r} is not mapped by any requested element")
        for item in built_ids
        if item not in by_built and item not in {entry.built for entry in sheet.entries}
    )
    return FidelityReport(requested=len(seen_requested), built=len(built_ids), findings=tuple(findings))

"""The ``platform-impact`` routine: the impact report of the project's surface as routine findings.

Options (``[routines.platform-impact] options``): ``window_days`` (default 30) bounds the records read and
``stale_days`` (default 14) is how old the newest stored record may be before the store counts as not kept up to date.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import TYPE_CHECKING

from bricksmith.errors import ValidationError
from bricksmith.platformkb.config import load_config
from bricksmith.platformkb.impact import WINDOW_DAYS, build_report
from bricksmith.platformkb.store import Store
from bricksmith.platformkb.surface import project_surface
from bricksmith.platformkb.triage import Triage
from bricksmith.routines.model import ATTENTION, FAILED, OK, UNKNOWN, RoutineFinding, RoutineResult

if TYPE_CHECKING:
    from bricksmith.routines.model import RoutineContext

STALE_DAYS = 14
_SEVERITY = {"high": "critical", "medium": "warning", "low": "info"}


def _days(context: RoutineContext, name: str, default: int) -> int:
    value = context.options.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        msg = f"platform-impact option {name} must be a positive integer"
        raise ValidationError(msg)
    return value


def platform_impact(context: RoutineContext) -> RoutineResult:
    """Return ``failed`` on an untriaged high finding, ``attention`` on lower ones, ``unknown`` on a stale store."""
    window, stale = _days(context, "window_days", WINDOW_DAYS), _days(context, "stale_days", STALE_DAYS)
    config = load_config(context.root)
    records = Store(config.dir).load()
    today = context.clock().date()
    if not records:
        return RoutineResult(UNKNOWN, summary=f"no platform records under {config.dir}; run `platform sync`")
    newest = max(record.published for record in records)
    if date.fromisoformat(newest[:10]) < today - timedelta(days=stale):
        return RoutineResult(UNKNOWN, summary=f"the newest platform record is from {newest}, older than {stale} days")
    report = build_report(
        records,
        project_surface(context.root),
        Triage(config.dir).load(),
        since=(today - timedelta(days=window)).isoformat(),
    )
    findings = tuple(
        RoutineFinding(
            finding.code,
            _SEVERITY[finding.severity],
            finding.item.id,
            f"{finding.impact}: {finding.record.title} ({finding.record.url}; record {finding.record.id})",
        )
        for finding in report.open
    )
    if report.blocking:
        return RoutineResult(FAILED, findings, (), f"{len(report.blocking)} untriaged high finding(s)")
    if findings:
        return RoutineResult(ATTENTION, findings, (), f"{len(findings)} untriaged finding(s)")
    return RoutineResult(OK, (), (), "no untriaged platform findings")

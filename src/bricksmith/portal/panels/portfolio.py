"""The ``portfolio`` panel: epics with progress per wave, and the calendar of the work over its dates.

Everything comes from a :class:`~bricksmith.portal.work.WorkSource`. The panel is read-only and invents nothing:
a date is the schedule's own ``start``, ``target`` or ``end``, and a spec with none of them is listed apart, never
placed on the calendar. The critical path and the slip are the schedule's, not derived here.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from bricksmith.app.guards import Refused
from bricksmith.portal.panel import Link, Panel, Summary

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.portal.panel import PortalContext, Read
    from bricksmith.portal.work.models import Epic, EpicMember, ScheduleNode, SpecSummary
    from bricksmith.portal.work.source import WorkSource

CQ = "cq specs"
STORE_BRANCH = "quenching"
ZOOMS = ("week", "month")


def _store_sha(project: Path) -> str:
    """Return the sha of the store branch (local, else ``origin``), or ``""`` when there is none."""
    for ref in (f"refs/heads/{STORE_BRANCH}", f"refs/remotes/origin/{STORE_BRANCH}"):
        try:
            done = subprocess.run(  # noqa: S603 - fixed git argv, no shell
                ["git", "-C", str(project), "rev-parse", "--verify", "--quiet", ref],  # noqa: S607
                capture_output=True, text=True, timeout=10, check=False,
            )  # fmt: skip
        except (OSError, subprocess.SubprocessError):
            return ""
        if done.returncode == 0:
            return done.stdout.strip()
    return ""


def _refuse(error: Exception) -> NoReturn:
    """Turn a work-source error into the HTTP refusal the screen shows."""
    from bricksmith.portal.work.source import WorkError  # noqa: PLC0415 - loaded where used

    if isinstance(error, WorkError):
        raise Refused(422, f"{error.code}: {error.message}" if error.message else error.code) from error
    raise error


def _day(value: str | None) -> str | None:
    """Return ``value`` when it is an ISO calendar date, else ``None`` (an unreadable date is no date)."""
    if not value:
        return None
    try:
        date.fromisoformat(str(value)[:10])
    except ValueError:
        return None
    return str(value)[:10]


@dataclass(frozen=True)
class Span:
    """The dated extent of one schedule node."""

    start: str
    end: str
    milestone: bool


def _span(node: ScheduleNode) -> Span | None:
    """Return the bar of ``node`` from its own dates, or ``None`` when it has none."""
    start, target, end = _day(node.start), _day(node.target), _day(node.end)
    first, last = start or target or end, end or target or start
    if first is None or last is None:
        return None
    first, last = min(first, last), max(first, last)
    return Span(first, last, milestone=start is None and end is None)


def _blocked(stage: str | None, waiting_on: tuple[str, ...]) -> bool:
    return stage == "blocked" or bool(waiting_on)


def _waves(epic: Epic, members: list[EpicMember]) -> list[dict[str, Any]]:
    """Return done, blocked and total members per wave, titled from the epic's groups."""
    waves = []
    for group in sorted({m.group for m in members if m.group is not None}):
        of = [m for m in members if m.group == group]
        waves.append({
            "wave": group, "title": epic.groups[group - 1] if 0 < group <= len(epic.groups) else f"Wave {group}",
            "done": sum(1 for m in of if m.status == "done"),
            "blocked": sum(1 for m in of if m.status != "done" and _blocked(m.stage, m.waiting_on)),
            "total": len(of),
        })  # fmt: skip
    return waves


def _mix(members: list[EpicMember]) -> dict[str, int]:
    mix: dict[str, int] = {}
    for m in members:
        mix[m.stage or "unknown"] = mix.get(m.stage or "unknown", 0) + 1
    return mix


def _risk(members: list[EpicMember], slips: Mapping[str, int]) -> list[dict[str, Any]]:
    """Return the open members that are blocked or slipping, each with the reason in words."""
    found = []
    for m in members:
        if m.status == "done":
            continue
        reasons = []
        if _blocked(m.stage, m.waiting_on):
            reasons.append(f"blocked on {', '.join(m.waiting_on)}" if m.waiting_on else "blocked")
        if m.spec and m.spec in slips:
            reasons.append(f"slipping {slips[m.spec]} days")
        if reasons:
            found.append({"label": m.label, "title": m.title, "spec": m.spec, "reason": "; ".join(reasons)})
    return found


class Portfolio(Panel):
    """Epics as rows with wave progress, and the Gantt of the work source's schedule."""

    id = "portfolio"
    title = "Portfolio"
    section = "work"
    order = 10
    icon = "portfolio"
    links = (Link("", "Portfolio", "portfolio"), Link("gantt", "Gantt", "gantt"))
    screen = Path(__file__).parent.parent / "static" / "screens" / "portfolio.js"
    source = "quenching spec store"
    cli = f"{CQ} schedule --json"

    def __init__(self, source: WorkSource | None = None) -> None:
        """Use ``source`` (tests), or open the project's own work source on first use."""
        self._source = source
        self._opened: dict[Path, WorkSource] = {}

    def work(self, ctx: PortalContext) -> WorkSource:
        """Return the work source of the context's project, opened once."""
        if self._source is not None:
            return self._source
        if ctx.project not in self._opened:
            from bricksmith.portal.work.factory import open_work_source  # noqa: PLC0415 - loaded where used

            self._opened[ctx.project] = open_work_source(ctx.project)
        return self._opened[ctx.project]

    def available(self, ctx: PortalContext) -> str | None:
        """Return why no work source can open: neither a launcher nor a store branch."""
        if self._source is not None:
            return None
        from bricksmith.portal.work.cli import resolve_launcher  # noqa: PLC0415 - loaded where used

        if resolve_launcher(ctx.project) is not None or _store_sha(ctx.project):
            return None
        return f"no quenching launcher (.agents/quenching/bin/cq) and no {STORE_BRANCH} store branch in this project"

    def version(self, ctx: PortalContext) -> str:
        """Return the store branch's sha, so the read cache refreshes when the store moves."""
        return _store_sha(ctx.project)

    def reads(self) -> Mapping[str, Read]:
        """Return the portfolio and the gantt."""
        return {"portfolio": self.portfolio, "gantt": self.gantt}

    # -- shared -------------------------------------------------------------------------

    def _open_epics(self, ctx: PortalContext) -> list[SpecSummary]:
        return [e for e in self.work(ctx).epics() if e.phase == "plans"]

    def _slips(self, ctx: PortalContext) -> dict[str, int]:
        return {n.id: n.slip_days for n in self.work(ctx).schedule().nodes if n.slip_days > 0}

    def _row(
        self,
        ctx: PortalContext,
        summary: SpecSummary,
        spans: Mapping[str, Span],
        slips: Mapping[str, int],
        tagged: set[str] | None,
    ) -> dict[str, Any] | None:
        try:
            epic: Epic = self.work(ctx).epic(summary.id)
        except Exception as error:  # noqa: BLE001 - one unreadable epic is its own row, never the page's failure
            if tagged is not None:
                return None  # an epic that cannot be read cannot match a tag
            return {"id": summary.id, "title": summary.title, "error": str(error), "waves": [], "mix": {},
                    "at_risk": [], "dates": None, "progress": None}  # fmt: skip
        members = [m for m in epic.members if tagged is None or (m.spec in tagged)]
        if tagged is not None and not members:
            return None
        waves, mix, at_risk = _waves(epic, members), _mix(members), _risk(members, slips)
        dated = [spans[m.spec] for m in members if m.spec and m.spec in spans]
        dates = {"start": min(s.start for s in dated), "end": max(s.end for s in dated)} if dated else None
        return {
            "id": summary.id, "title": summary.title, "error": None, "waves": waves, "mix": mix, "at_risk": at_risk,
            "dates": dates, "progress": {"done": epic.progress.done, "total": epic.progress.total,
                                         "blocked": epic.progress.blocked, "ready": epic.progress.ready},
        }  # fmt: skip

    def _spans(self, ctx: PortalContext) -> dict[str, Span]:
        found = {}
        for node in self.work(ctx).schedule().nodes:
            span = _span(node)
            if span is not None:
                found[node.id] = span
        return found

    def _tagged(self, ctx: PortalContext, tag: str) -> set[str] | None:
        if not tag:
            return None
        return {s.id for s in self.work(ctx).specs() if tag in s.tags}

    # -- summary ------------------------------------------------------------------------

    def summary(self, ctx: PortalContext) -> Summary:
        """Count the epics and the members at risk."""
        rows = self.portfolio(ctx, {})["rows"]
        risk = sum(len(r["at_risk"]) for r in rows)
        text = f"{len(rows)} epics · {risk} members at risk"
        return Summary("attention" if risk else "ok", risk, text, self.source)

    # -- reads --------------------------------------------------------------------------

    def portfolio(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Return every open epic as a row, filtered by ``tag``."""
        tag = query.get("tag", "")
        try:
            work = self.work(ctx)
            epics = self._open_epics(ctx)
            spans, slips = self._spans(ctx), self._slips(ctx)
            tagged = self._tagged(ctx, tag)
            tags = sorted({t for s in work.specs() for t in s.tags})
        except Exception as error:  # noqa: BLE001 - mapped to the refusal the screen shows
            _refuse(error)
        rows = [r for e in epics if (r := self._row(ctx, e, spans, slips, tagged)) is not None]
        return {"rows": rows, "tags": tags, "filters": {"tag": tag}, "cli": f"{CQ} status <epic> --json"}

    def gantt(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Return the dated bars, the edges between them, the critical path and the specs without dates."""
        zoom = query.get("zoom", "week") or "week"
        if zoom not in ZOOMS:
            raise Refused(422, f"zoom must be one of {', '.join(ZOOMS)}")
        epic_id, tag = query.get("epic", "").lstrip("#"), query.get("tag", "")
        try:
            work = self.work(ctx)
            schedule = work.schedule()
            members = None
            if epic_id:
                members = {m.spec for m in work.epic(epic_id).members if m.spec}
            tagged = self._tagged(ctx, tag)
            epics = [{"id": e.id, "title": e.title} for e in self._open_epics(ctx)]
        except Exception as error:  # noqa: BLE001 - mapped to the refusal the screen shows
            _refuse(error)
        nodes = [
            n for n in schedule.nodes
            if (members is None or n.id in members) and (tagged is None or n.id in tagged)
        ]  # fmt: skip
        shown = {n.id for n in nodes}
        bars, undated = [], []
        for node in nodes:
            span = _span(node)
            if span is None:
                if node.phase == "plans":
                    undated.append({"id": node.id, "title": node.title})
                continue
            bars.append({
                "id": node.id, "title": node.title, "start": span.start, "end": span.end, "milestone": span.milestone,
                "critical": node.critical, "slip_days": node.slip_days, "phase": node.phase,
                "depends_on": [d for d in node.depends_on if d in shown],
            })  # fmt: skip
        bar_ids = {b["id"] for b in bars}
        reason = None
        if not schedule.nodes:
            reason = "this work source derives no schedule (the read-only store fallback has none)"
        elif not bars:
            reason = "no spec in this view has a start, target or end date"
        return {
            "bars": bars,
            "edges": [{"from": d, "to": b["id"]} for b in bars for d in b["depends_on"] if d in bar_ids],
            "critical_path": list(schedule.critical_path), "undated": undated,
            "today": datetime.now(UTC).date().isoformat(),
            "zoom": zoom, "epics": epics, "filters": {"epic": epic_id, "tag": tag}, "reason": reason,
            "cli": f"{CQ} schedule --json",
        }  # fmt: skip


PANEL = Portfolio()

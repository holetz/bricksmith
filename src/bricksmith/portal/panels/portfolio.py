"""The ``portfolio`` panel: epics with the state of their specs, and the calendar of the work over its dates.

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
BUILDING = ("approved", "executing")  # the stages the epic view of Tasks counts as in progress
KINDS = ("done", "building", "open", "blocked")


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


def _kind(member: EpicMember) -> str:
    """Return one of ``KINDS``: a member counts once, done before blocked before in progress."""
    if member.status == "done":
        return "done"
    if _blocked(member.stage, member.waiting_on):
        return "blocked"
    return "building" if member.stage in BUILDING else "open"


def _counts(members: list[EpicMember]) -> dict[str, int]:
    kinds = [_kind(m) for m in members]
    return {**{k: kinds.count(k) for k in KINDS}, "total": len(members)}


def _waves(epic: Epic, members: list[EpicMember]) -> list[dict[str, Any]]:
    """Return the state counts per wave, titled from the epic's groups."""
    waves = []
    for group in sorted({m.group for m in members if m.group is not None}):
        of = [m for m in members if m.group == group]
        title = epic.groups[group - 1] if 0 < group <= len(epic.groups) else f"Wave {group}"
        waves.append({"wave": group, "title": title, **_counts(of)})
    return waves


def _health(
    counts: Mapping[str, int],
    slipping: list[int],
    dates: Mapping[str, str] | None,
    target: str | None,
    own_end: str | None = None,
) -> dict[str, str]:
    """Return the state of an epic in one word, its tone and the reason, from what the two reads say.

    ``own_end`` is the epic's declared end: the schedule never derives it from the members, so it can be the later one.
    """
    total, blocked = counts["total"], counts["blocked"]
    specs_end = dates["end"] if dates else ""
    last = max(specs_end, own_end or "")
    if not total:
        key, tone, label, reason = "empty", "neutral", "No specs", "it lists no specs"
    elif counts["done"] == total:
        key, tone, label, reason = "done", "ok", "Done", "every spec is done"
    elif slipping:
        key, tone, label = "slipping", "critical", "Slipping"
        reason = f"{_specs_word(len(slipping))} slipping, up to {max(slipping)} days"
        reason += f"; {blocked} blocked" if blocked else ""
    elif blocked:
        key, tone, label = "blocked", "attention", "Blocked"
        reason = f"{blocked} of {_specs_word(total)} blocked"
    elif target and last > target:
        key, tone, label = "late", "attention", "Past target"
        reason = f"{'specs end' if last == specs_end else 'the epic ends'} {last}, after the target {target}"
    elif dates is None:
        key, tone, label, reason = "undated", "neutral", "No dates", "no spec has a date"
    else:
        key, tone, label, reason = "clear", "ok", "On track", "nothing blocked or slipping"
    return {"key": key, "tone": tone, "label": label, "reason": reason}


def _specs_word(n: int) -> str:
    return f"{n} spec" if n == 1 else f"{n} specs"


def _bar_state(bar: Mapping[str, Any], stage: str | None, kinds: Mapping[str, str]) -> str:
    """Return the state of a bar: archived is done, then what its epic says, then the spec's own stage."""
    if "archive" in (bar["phase"], stage):
        return "done"
    if bar["id"] in kinds:
        return kinds[bar["id"]]
    if stage == "blocked":
        return "blocked"
    return "building" if stage in BUILDING else "open"


def _empty_reason(nodes: tuple[ScheduleNode, ...], bars: list[dict[str, Any]]) -> str | None:
    """Say why the calendar has nothing to draw, or ``None`` when it has bars."""
    if not nodes:
        return "this work source derives no schedule (the read-only store fallback has none)"
    return None if bars else "no spec in this view has a start, target or end date"


def _figures(rows: list[dict[str, Any]], members: Mapping[str, tuple[str, bool]]) -> dict[str, int]:
    """Count the open epics and their specs, each spec once however many epics list it."""
    kinds = [kind for kind, _ in members.values()]
    return {
        "epics": len(rows),
        "unreadable": sum(1 for r in rows if r["error"]),
        "total": len(members),
        "done": kinds.count("done"),
        "blocked": kinds.count("blocked"),
        "slipping": sum(1 for _, slips in members.values() if slips),
        "at_risk": sum(1 for kind, slips in members.values() if kind == "blocked" or slips),
    }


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

    def _row(
        self,
        ctx: PortalContext,
        summary: SpecSummary,
        nodes: Mapping[str, ScheduleNode],
        tagged: set[str] | None,
        seen: dict[str, tuple[str, bool]],
    ) -> dict[str, Any] | None:
        """Return one epic's row and add its members to ``seen`` as ``{spec: (kind, slipping)}``."""
        head = {
            "id": summary.id, "title": summary.title, "rank": summary.rank, "owner": summary.assignee,
            "tags": list(summary.tags), "target": _day(nodes[summary.id].target) if summary.id in nodes else None,
        }  # fmt: skip
        try:
            epic: Epic = self.work(ctx).epic(summary.id)
        except Exception as error:  # noqa: BLE001 - one unreadable epic is its own row, never the page's failure
            if tagged is not None:
                return None  # an epic that cannot be read cannot match a tag
            health = {"key": "unreadable", "tone": "critical", "label": "Unreadable", "reason": "it could not be read"}
            return {**head, "error": str(error), "waves": [], "mix": {}, "at_risk": [], "dates": None,
                    "counts": _counts([]), "health": health}  # fmt: skip
        members = [m for m in epic.members if tagged is None or (m.spec in tagged)]
        if tagged is not None and not members:
            return None
        own_end = _day(nodes[summary.id].end) if summary.id in nodes else None
        slips = {s: n.slip_days for s, n in nodes.items() if n.slip_days > 0}
        own = [node for m in members if (node := nodes.get(m.spec or "")) is not None]
        dated = [span for node in own if (span := _span(node)) is not None]
        dates = {"start": min(s.start for s in dated), "end": max(s.end for s in dated)} if dated else None
        slipping = []
        for m in members:
            days = 0 if m.status == "done" else slips.get(m.spec or "", 0)
            seen[m.spec or f"{summary.id}:{m.label}"] = (_kind(m), days > 0)
            if days:
                slipping.append(days)
        counts = _counts(members)
        return {
            **head, "error": None, "waves": _waves(epic, members), "mix": _mix(members),
            "at_risk": _risk(members, slips), "dates": dates, "counts": counts,
            "health": _health(counts, slipping, dates, head["target"], own_end),
        }  # fmt: skip

    def _groups(
        self, ctx: PortalContext, epics: list[SpecSummary], tagged: set[str] | None, bars: Mapping[str, ScheduleNode]
    ) -> tuple[list[dict[str, Any]], dict[str, str], list[str]]:
        """Return the epics that have a bar, the state of each member and the ids of the epics that did not read."""
        groups, kinds, unreadable = [], {}, []
        for summary in epics:
            try:
                epic = self.work(ctx).epic(summary.id)
            except Exception:  # noqa: BLE001 - its specs are drawn without a group and the screen names it
                unreadable.append(summary.id)
                continue
            members = [m for m in epic.members if tagged is None or (m.spec in tagged)]
            kinds.update({m.spec: _kind(m) for m in members if m.spec})
            shown = [m.spec for m in members if m.spec in bars]
            if not shown and summary.id not in bars:
                continue
            node = bars.get(summary.id)
            groups.append({
                "id": summary.id, "title": summary.title or epic.summary.title, "rank": summary.rank,
                "bars": shown, "counts": _counts(members), "own": node is not None,
            })  # fmt: skip
        return groups, kinds, unreadable

    def _tagged(self, ctx: PortalContext, tag: str) -> set[str] | None:
        if not tag:
            return None
        return {s.id for s in self.work(ctx).specs() if tag in s.tags}

    # -- summary ------------------------------------------------------------------------

    def summary(self, ctx: PortalContext) -> Summary:
        """Count the epics, the specs at risk, the epics past their target and those that could not be read."""
        found = self.portfolio(ctx, {})
        figures, late = found["figures"], sum(r["health"]["key"] == "late" for r in found["rows"])
        risk = figures["at_risk"]
        text = f"{figures['epics']} epics · {_specs_word(risk)} at risk"
        text += f" · {late} past target" if late else ""
        text += f" · {figures['unreadable']} could not be read" if figures["unreadable"] else ""
        return Summary("attention" if risk else "ok", risk, text, self.source)

    # -- reads --------------------------------------------------------------------------

    def portfolio(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Return every open epic as a row, filtered by ``tag``."""
        tag = query.get("tag", "")
        try:
            work = self.work(ctx)
            epics = self._open_epics(ctx)
            nodes = {n.id: n for n in work.schedule().nodes}
            tagged = self._tagged(ctx, tag)
            tags = sorted({t for s in work.specs() for t in s.tags})
        except Exception as error:  # noqa: BLE001 - mapped to the refusal the screen shows
            _refuse(error)
        seen: dict[str, tuple[str, bool]] = {}
        rows = [r for e in epics if (r := self._row(ctx, e, nodes, tagged, seen)) is not None]
        return {
            "rows": rows, "figures": _figures(rows, seen), "tags": tags, "filters": {"tag": tag},
            "cli": f"{CQ} status <epic> --json",
        }  # fmt: skip

    def gantt(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Return the dated bars, the edges between them, the critical path and the specs without dates."""
        zoom = query.get("zoom", "week") or "week"
        if zoom not in ZOOMS:
            raise Refused(422, f"zoom must be one of {', '.join(ZOOMS)}")
        epic_id, tag = query.get("epic", "").lstrip("#"), query.get("tag", "")
        try:
            work = self.work(ctx)
            schedule = work.schedule()
            members, chosen = None, None
            if epic_id:
                chosen = work.epic(epic_id)
                members = {m.spec for m in chosen.members if m.spec}
            tagged = self._tagged(ctx, tag)
            opened = self._open_epics(ctx)
            stages = {s.id: s.stage for s in work.specs()}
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
        drawn = {n.id: n for n in nodes if n.id in bar_ids}
        within = opened if chosen is None else [chosen.summary]
        groups, kinds, unreadable = self._groups(ctx, within, tagged, drawn) if bars else ([], {}, [])
        targets = {n.id: _day(n.target) for n in schedule.nodes}
        for bar in bars:
            bar["state"] = _bar_state(bar, stages.get(bar["id"]), kinds)
        for group in groups:
            group["target"] = targets.get(group["id"])
        # An epic without dates of its own is on the calendar through its specs, so it is not listed as undated.
        grouped = {g["id"] for g in groups if g["bars"]}
        undated = [u for u in undated if u["id"] not in grouped]
        return {
            "bars": bars,
            "edges": [{"from": d, "to": b["id"]} for b in bars for d in b["depends_on"] if d in bar_ids],
            "critical_path": list(schedule.critical_path), "undated": undated,
            "groups": groups, "unreadable": unreadable,
            "today": datetime.now(UTC).date().isoformat(),
            "zoom": zoom, "epics": [{"id": e.id, "title": e.title} for e in opened],
            "filters": {"epic": epic_id, "tag": tag}, "reason": _empty_reason(schedule.nodes, bars),
            "cli": f"{CQ} schedule --json",
        }  # fmt: skip


PANEL = Portfolio()

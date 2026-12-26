"""The ``portfolio`` panel: epics with the state of their specs, and the calendar of the work over its dates.

Everything comes from a :class:`~bricksmith.portal.work.WorkSource`. The panel is read-only and invents nothing:
a date is the schedule's own ``start``, ``target`` or ``end``, and a spec with none of them is listed apart, never
placed on the calendar. The critical path and the slip are the schedule's, not derived here.
"""

from __future__ import annotations

import subprocess
from datetime import date, timedelta
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING, Any

from bricksmith.app.guards import Refused
from bricksmith.portal.panel import Link, Panel, Partial, Summary
from bricksmith.portal.work import days
from bricksmith.portal.work.health import (
    BUILDING,
    blocked,
    counts_of,
    dates_of,
    day,
    epic_health,
    kind_of,
    past_target,
    span,
    specs_word,
)
from bricksmith.portal.work.refusals import refuse_read
from bricksmith.portal.work.source import WorkError, code_of

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.portal.panel import PortalContext, Read
    from bricksmith.portal.work.models import Epic, EpicMember, Schedule, ScheduleNode, SpecSummary
    from bricksmith.portal.work.source import WorkSource

CQ = "cq specs"
STORE_BRANCH = "quenching"
ZOOMS = ("week", "month")
#: The days of deliveries the key figures count, today included.
WINDOW = 30
#: Fewer deliveries with both dates than this and there is no median.
MEDIAN_FLOOR = 5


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


def _waves(epic: Epic, members: list[EpicMember]) -> list[dict[str, Any]]:
    """Return the state counts per wave, titled from the epic's groups."""
    waves = []
    for group in sorted({m.group for m in members if m.group is not None}):
        of = [m for m in members if m.group == group]
        title = epic.groups[group - 1] if 0 < group <= len(epic.groups) else f"Wave {group}"
        waves.append({"wave": group, "title": title, **counts_of(of)})
    return waves


def _bar_state(bar: Mapping[str, Any], stage: str | None, kinds: Mapping[str, str]) -> str:
    """Return the state of a bar.

    The epic's verdict on its member wins, so the bar agrees with the count; for a spec no epic judges, archived is
    done, then the spec's own stage.
    """
    if bar["id"] in kinds:
        return kinds[bar["id"]]
    if "archive" in (bar["phase"], stage):
        return "done"
    if stage == "blocked":
        return "blocked"
    return "building" if stage in BUILDING else "open"


def _empty_reason(schedule: Schedule, bars: list[dict[str, Any]]) -> str | None:
    """Say why the calendar has nothing to draw, or ``None`` when it has bars."""
    if schedule.unread:
        return schedule.unread
    if not schedule.nodes:
        return "no open spec in this store"
    return None if bars else "no spec in this view has a start, target or end date"


def _figures(
    rows: list[dict[str, Any]], unreadable: int, members: Mapping[str, tuple[str, bool, bool]]
) -> dict[str, int]:
    """Count the open epics and their specs, each spec once however many epics list it."""
    kinds = [kind for kind, _, _ in members.values()]
    unchecked = sum(1 for _, _, missed in members.values() if missed)
    found = {"unchecked": unchecked} if unchecked else {}  # specs whose blocked tasks were not read
    if unmerged := kinds.count("unmerged"):
        found["unmerged"] = unmerged
    return found | {
        "epics": len(rows),
        "unreadable": unreadable,
        "past_target": sum(1 for r in rows if r["past_target"]),
        "total": len(kinds) - kinds.count("dropped"),
        "done": kinds.count("done"),
        "unread": kinds.count("unread"),
        "blocked": kinds.count("blocked"),
        "slipping": sum(1 for _, slips, _ in members.values() if slips),
        "at_risk": sum(1 for kind, slips, _ in members.values() if kind == "blocked" or slips),
    }


def _quarter(target: str | None) -> str | None:
    """Return ``Q1 2027`` for a date, else ``None``."""
    if not (found := day(target)):
        return None
    return f"Q{(int(found[5:7]) - 1) // 3 + 1} {found[:4]}"


def _next_step(members: list[EpicMember]) -> tuple[dict[str, Any] | None, bool, bool]:
    """Return the first member known to be open that waits for nothing, else why there is none.

    The two flags say that every open member waits, or that a member whose state or blocked tasks were not read may
    be the one.
    """
    opened = [(m, kind) for m in members if (kind := kind_of(m)) not in ("done", "dropped")]
    for m, kind in opened:
        if kind != "unread" and not m.tasks_unread and not blocked(m) and not m.waiting_on:
            return {"label": m.label, "title": m.title, "spec": m.spec}, False, False
    unread = any(kind == "unread" or (m.tasks_unread and not blocked(m) and not m.waiting_on) for m, kind in opened)
    return None, bool(opened) and not unread, unread


def _mix(members: list[EpicMember]) -> dict[str, int]:
    mix: dict[str, int] = {}
    for m in members:
        kind = kind_of(m)
        word = {"dropped": "dropped", "unread": "not read", "unmerged": "not merged"}.get(kind) or m.stage or "unknown"
        mix[word] = mix.get(word, 0) + 1
    return mix


def _risk(members: list[EpicMember], slips: Mapping[str, int]) -> list[dict[str, Any]]:
    """Return the open members that are blocked or slipping, each with the reason in words."""
    found = []
    for m in members:
        if kind_of(m) in ("done", "dropped"):
            continue
        reasons = []
        if blocked(m):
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
    cli = f"{CQ} schedule --all --json"

    def __init__(self, source: WorkSource | None = None, today: Callable[[], date] | None = None) -> None:
        """Use ``source`` and ``today`` (tests), or the project's work source, opened on first use, and the clock."""
        self._source = source
        self._today = today or days.today
        self._opened: dict[Path, WorkSource] = {}

    def work(self, ctx: PortalContext) -> WorkSource:
        """Return the work source of the context's project, opened once."""
        if self._source is not None:
            return self._source
        if ctx.project not in self._opened:
            from bricksmith.portal.work.factory import open_work_source  # noqa: PLC0415 - loaded where used

            self._opened[ctx.project] = open_work_source(ctx.project)
        return self._opened[ctx.project]

    def renew(self, ctx: PortalContext) -> None:
        """Drop the launcher's answers, so what is read next comes from the store."""
        from bricksmith.portal.work.factory import forget  # noqa: PLC0415 - loaded where used

        forget(self._source or self._opened.get(ctx.project))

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
        """Return the portfolio, its deliveries and the gantt."""
        return {"portfolio": self.portfolio, "deliveries": self.deliveries, "gantt": self.gantt}

    # -- shared -------------------------------------------------------------------------

    def _open_epics(self, ctx: PortalContext) -> list[SpecSummary]:
        return [e for e in self.work(ctx).epics() if e.phase == "plans"]

    def _row(
        self,
        ctx: PortalContext,
        summary: SpecSummary,
        schedule: Schedule,
        tagged: set[str] | None,
        seen: dict[str, tuple[str, bool, bool]],
    ) -> dict[str, Any] | None:
        """Return one epic's row and add its members to ``seen`` as ``{spec: (kind, slipping, tasks not read)}``."""
        own = dates_of(summary.id, (), schedule)
        target = own.target or day(summary.target)
        head = {
            "id": summary.id, "title": summary.title, "rank": summary.rank, "owner": summary.owner,
            "team": summary.team, "tags": list(summary.tags), "target": target, "quarter": _quarter(target),
        }  # fmt: skip
        try:
            epic: Epic = self.work(ctx).epic(summary.id)
        except Exception as error:  # noqa: BLE001 - one unreadable epic is its own row, never the page's failure
            health = {"key": "unreadable", "tone": "critical", "label": "Unreadable", "reason": "it could not be read"}
            why = code_of(error) if isinstance(error, WorkError) else type(error).__name__
            return {**head, "error": why, "waves": [], "mix": {}, "at_risk": [], "dates": None,
                    "counts": counts_of([]), "health": health, "past_target": False, "next": None,
                    "all_waiting": False, "next_unread": True}  # fmt: skip
        members = [m for m in epic.members if tagged is None or (m.spec in tagged)]
        if tagged is not None and not members:
            return None
        slips = {n.id: n.slip_days for n in schedule.nodes if n.slip_days > 0}
        for m in members:
            kind = kind_of(m)
            seen[m.spec or f"{summary.id}:{m.label}"] = (
                kind,
                kind not in ("done", "dropped") and (m.spec or "") in slips,
                bool(m.tasks_unread) and kind in ("open", "building", "unmerged"),
            )
        counts, dates, today = counts_of(members), dates_of(summary.id, members, schedule), self._today()
        step, all_waiting, next_unread = _next_step(list(epic.members))  # the epic's, whatever tag filters the row
        # What the epic itself says wins over its list row, which the launcher gives without owner or target.
        own_target = own.target or day(epic.summary.target) or head["target"]
        return {
            **head, "owner": epic.summary.owner or head["owner"], "team": epic.summary.team or head["team"],
            "target": own_target, "quarter": _quarter(own_target), "next": step, "all_waiting": all_waiting,
            "next_unread": next_unread,
            "error": None, "waves": _waves(epic, members), "mix": _mix(members),
            "at_risk": _risk(members, slips), "counts": counts,
            "dates": {"start": dates.start, "end": dates.end} if dates.end else None,
            "health": epic_health(summary.id, members, schedule, today),
            "past_target": past_target(counts, dates, today),
        }  # fmt: skip

    def _groups(
        self,
        ctx: PortalContext,
        epics: list[SpecSummary],
        tagged: set[str] | None,
        bars: Mapping[str, ScheduleNode],
        schedule: Schedule,
    ) -> tuple[list[dict[str, Any]], dict[str, str], list[str], str]:
        """Return the epics that have a bar, the state of each member and the ids of the epics that did not read.

        The text says why the tasks of a member of those epics were not read, ``""`` when all were.
        """
        groups, kinds, unreadable, missed = [], {}, [], ""
        for summary in epics:
            try:
                epic = self.work(ctx).epic(summary.id)
            except Exception:  # noqa: BLE001 - its specs are drawn without a group and the screen names it
                unreadable.append(summary.id)
                continue
            members = [m for m in epic.members if tagged is None or (m.spec in tagged)]
            kinds.update({m.spec: kind_of(m) for m in members if m.spec})
            shown = [m.spec for m in members if m.spec in bars]
            if not shown and summary.id not in bars:
                continue
            # an unmerged member is archived: its unread tasks are on no row of the open specs
            missed = missed or next((m.tasks_unread for m in members if m.tasks_unread), "")
            node = bars.get(summary.id)
            groups.append({
                "id": summary.id, "title": summary.title or epic.summary.title, "rank": summary.rank,
                "bars": shown, "counts": counts_of(members), "own": node is not None,
                "health": epic_health(summary.id, members, schedule, self._today()),
            })  # fmt: skip
        return groups, kinds, unreadable, missed

    def _tagged(self, ctx: PortalContext, tag: str) -> set[str] | None:
        if not tag:
            return None
        return {s.id for s in self.work(ctx).specs() if tag in s.tags}

    # -- summary ------------------------------------------------------------------------

    def summary(self, ctx: PortalContext) -> Summary:
        """Count the epics, the specs at risk, the epics past their target and those that could not be read.

        A late epic is ``attention`` like a spec at risk. With neither, an epic or a schedule that could not be read
        leaves the state ``unknown``, and a count over what was read is a floor.
        """
        found = self.portfolio(ctx, {})
        figures, unread = found["figures"], found["dates_unread"]
        risk, late, missing = figures["at_risk"], figures["past_target"], figures["unreadable"]
        hidden, unchecked = figures["unread"], figures.get("unchecked", 0)
        partial = bool(missing or unread or hidden or unchecked)
        floor = "at least " if partial else ""
        parts = [
            f"{figures['epics']} epics",
            f"{floor}{specs_word(risk)} at risk" if risk or not partial else "",
            f"{floor}{late} past target" if late else "",
            f"{missing} could not be read" if missing else "",
            f"{specs_word(hidden)} not read" if hidden else "",
            f"blocked tasks of {specs_word(unchecked)} not read" if unchecked else "",
            unread,
        ]
        worse = risk or any(
            r["health"]["key"] == "late" or (r["past_target"] and r["health"]["key"] != "done") for r in found["rows"]
        )
        state = "attention" if worse else "unknown" if partial else "ok"
        return Summary(state, risk, " · ".join(p for p in parts if p), self.source, partial=partial)

    # -- reads --------------------------------------------------------------------------

    def portfolio(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Return every open epic as a row, filtered by ``tag``."""
        tag = query.get("tag", "")
        try:
            work = self.work(ctx)
            epics = self._open_epics(ctx)
            schedule = work.schedule()
            tagged = self._tagged(ctx, tag)
            tags = sorted({t for s in work.specs() for t in s.tags})
        except Exception as error:  # noqa: BLE001 - mapped to the refusal the screen shows
            refuse_read(error)
        seen: dict[str, tuple[str, bool, bool]] = {}
        rows = [r for e in epics if (r := self._row(ctx, e, schedule, tagged, seen)) is not None]
        unreadable = sum(1 for r in rows if r["error"])
        if tagged is not None:
            rows = [r for r in rows if not r["error"]]  # nobody knows whether it has the tag: counted, not listed
        figures = _figures(rows, unreadable, seen)
        return (Partial if unreadable or figures["unread"] or "unchecked" in figures else dict)({
            "rows": rows, "figures": figures, "tags": tags, "filters": {"tag": tag},
            "dates_unread": schedule.unread,
            "people_unread": getattr(work, "people_unread", ""),
            "cli": f"{CQ} status <epic> --json",
        })  # fmt: skip

    def deliveries(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Return the specs closed as done in the last days and the median days from creation to delivery.

        A read of its own: the tray summary does not pay for it, and its failure takes nothing from the table.
        """
        tag = query.get("tag", "")
        since = (self._today() - timedelta(days=WINDOW - 1)).isoformat()
        try:
            found = self.work(ctx).deliveries(since)
        except Exception as error:  # noqa: BLE001 - mapped to the refusal the screen shows
            refuse_read(error)
        items = [d for d in found.items if not tag or tag in d.tags]
        days = [
            max(0, (date.fromisoformat(d.delivered) - date.fromisoformat(d.created)).days) for d in items if d.created
        ]
        partial = [
            text
            for text, holds in (
                ("the activity read was cut", found.cut),
                (f"{specs_word(found.untold)} archived without a readable outcome or day", found.untold),
                (f"{found.skipped} stored lines could not be read as events", found.skipped),
            )
            if holds
        ]
        return (Partial if partial else dict)({
            "since": since, "days": WINDOW, "unread": found.unread, "count": len(items), "partial": partial,
            "median_days": median(days) if len(days) >= MEDIAN_FLOOR else None, "dated": len(days),
            "floor": MEDIAN_FLOOR, "filters": {"tag": tag},
        })  # fmt: skip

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
            rows = work.specs()
            stages = {s.id: "blocked" if s.stuck else s.stage for s in rows}
            uncounted = next((s.tasks_unread for s in rows if s.phase == "plans" and s.tasks_unread), "")
        except Exception as error:  # noqa: BLE001 - mapped to the refusal the screen shows
            refuse_read(error)
        nodes = [
            n for n in schedule.nodes
            if (members is None or n.id in members) and (tagged is None or n.id in tagged)
        ]  # fmt: skip
        shown = {n.id for n in nodes}
        bars, undated = [], []
        for node in nodes:
            extent = span(node)
            if extent is None:
                if node.phase == "plans":
                    undated.append({"id": node.id, "title": node.title})
                continue
            bars.append({
                "id": node.id, "title": node.title, "start": extent.start, "end": extent.end,
                "milestone": extent.milestone,
                "critical": node.critical, "slip_days": node.slip_days, "phase": node.phase,
                "depends_on": [d for d in node.depends_on if d in shown],
            })  # fmt: skip
        bar_ids = {b["id"] for b in bars}
        drawn = {n.id: n for n in nodes if n.id in bar_ids}
        within = opened if chosen is None else [chosen.summary]
        found = self._groups(ctx, within, tagged, drawn, schedule) if bars else ([], {}, [], "")
        groups, kinds, unreadable, missed = found
        uncounted = uncounted or missed
        targets = {n.id: day(n.target) for n in schedule.nodes}
        for bar in bars:
            bar["state"] = _bar_state(bar, stages.get(bar["id"]), kinds)
        for group in groups:
            group["target"] = targets.get(group["id"])
        # An epic without dates of its own is on the calendar through its specs, so it is not listed as undated.
        grouped = {g["id"] for g in groups if g["bars"]}
        undated = [u for u in undated if u["id"] not in grouped]
        return (Partial if unreadable or uncounted or "unread" in kinds.values() else dict)({
            "bars": bars,
            "edges": [{"from": d, "to": b["id"]} for b in bars for d in b["depends_on"] if d in bar_ids],
            "critical_path": list(schedule.critical_path), "undated": undated,
            "groups": groups, "unreadable": unreadable,
            "today": self._today().isoformat(),
            "zoom": zoom, "epics": [{"id": e.id, "title": e.title} for e in opened],
            "filters": {"epic": epic_id, "tag": tag}, "reason": _empty_reason(schedule, bars),
            "dates_unread": schedule.unread,
            **({"tasks_unread": uncounted} if uncounted else {}),
            "cli": f"{CQ} schedule --all --json",
        })  # fmt: skip


PANEL = Portfolio()

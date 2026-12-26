"""The ``home`` panel: the portal's first screen, one card per panel and one queue of what waits for a person.

The figures and the queue come from the aggregate the shell already serves (``/api/panels`` and ``/api/inbox``, which
the tray's ``/api/summary`` counts). Its one read, ``now``, has the next scheduled runs, the starts and ends of the day
and the health of each domain. It starts no read of any source: it takes the last answers that Jobs, Runs and Stability
kept for this person (:mod:`bricksmith.portal.answers`) and says of each one whether it was read, when, and whether a
later read failed. Only the next runs are computed again, from the kept cron expressions, so that none has passed.

What "today" is depends on where the person is, so the read gives instants in UTC and the browser picks the day.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from bricksmith.errors import ValidationError
from bricksmith.portal.jobsource import job_link, next_fire
from bricksmith.portal.panel import Panel, Partial, Summary, heaviest

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.portal.answers import Answer
    from bricksmith.portal.panel import PortalContext, Read

#: How many next runs the screen gets.
NEXT = 5
#: How many starts and ends of one panel the screen gets, the newest ones.
EVENTS = 200


class Home(Panel):
    """The overview of every other panel."""

    id = "home"
    title = "Home"
    section = "overview"
    of_portal = True
    order = 0
    icon = "home"
    screen = Path(__file__).parent.parent / "static" / "screens" / "home.js"
    source = "every enabled panel's summary and inbox"
    cli = "bricksmith portal panels --project {project}"

    def __init__(self, now: Callable[[], datetime] | None = None) -> None:
        """Keep the clock (tests pin it)."""
        self._now = now or (lambda: datetime.now(UTC))

    def summary(self, ctx: object) -> Summary:  # noqa: ARG002 - the overview has no state of its own
        """Report ``ok``: the cards carry the other panels' states."""
        return Summary("ok", text="what waits for a person, across every panel", source=self.source)

    def reads(self) -> Mapping[str, Read]:
        """Return ``now``: the next runs, the starts and ends of the last day and the domains, as read last."""
        return {"now": self.read_now}

    def read_now(self, ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
        """Return the part of each panel; :class:`Partial`, because the answers behind it change without this read."""
        parts = {"jobs": self._jobs, "runs": _runs, "stability": _stability}
        return Partial({name: _part(ctx.answers.peek(name, ctx.identity), of) for name, of in parts.items()})

    def _jobs(self, found: dict[str, Any]) -> dict[str, Any]:
        recent = found["recent"]
        return {
            "next": self._next(found["jobs"]), "cap": found["cap"] if found["capped"] else 0,
            "since": recent["since"], "floors": recent["floors"],
            **_events(recent["runs"], lambda run: (run["job"], job_link(run.get("job_id")))),
        }  # fmt: skip

    def _next(self, jobs: list[dict[str, Any]]) -> dict[str, Any]:
        """Return the first :data:`NEXT` runs of the schedules that are on, and how many jobs have none to show."""
        now, found, paused, unknown = self._now(), [], 0, 0
        scheduled = [job for job in jobs if job["schedule"]]
        for job in scheduled:
            schedule = job["schedule"]
            if schedule["paused"]:
                paused += 1
                continue
            try:
                at = next_fire(schedule["expression"], schedule["timezone"], now)
            except ValidationError:
                unknown += 1
                continue
            found.append({
                "job": job["name"], "href": job_link(job["job_id"]), "timezone": schedule["timezone"],
                "at": at.isoformat(timespec="seconds"),
                "tasks": job["tasks"], "compute": job["compute"]["kind"],
            })  # fmt: skip
        found.sort(key=lambda run: (run["at"], run["job"].lower()))
        return {
            "runs": found[:NEXT], "count": len(found), "paused": paused, "unknown": unknown, "jobs": len(jobs),
            "unscheduled": len(jobs) - len(scheduled),
        }  # fmt: skip


def _part(answer: Answer | None, of: Callable[[dict[str, Any]], dict[str, Any]]) -> dict[str, Any]:
    """Return one panel's part: ``read`` is ``no`` before its first read ends and ``failed`` when none succeeded."""
    if answer is None:
        return {"read": "no"}
    if answer.at is None:
        return {"read": "failed"}
    return {"read": "yes", "at": answer.at.isoformat(timespec="seconds"), "behind": answer.failed, **of(answer.value)}


def _events(runs: list[dict[str, Any]], named: Callable[[dict[str, Any]], tuple[str, str]]) -> dict[str, Any]:
    """Return the starts and ends of ``runs``, newest first, and ``cut``: the time before which some were left out.

    ``seen`` stands for the start of a run whose log begins late. A run that was skipped never started. ``endless``
    marks a run that is over and whose end has no time.
    """
    events = []
    for run in runs:
        title, href = named(run)
        endless = not run["ended"] and run["state"] != "running"
        row = {"run": str(run["run_id"]), "title": title, "href": href, "state": run["state"], "endless": endless}
        if run["started"] and run["state"] != "skipped":
            events.append({**row, "what": "seen" if run.get("late") else "started", "at": run["started"]})
        if run["ended"]:
            events.append({**row, "what": "ended", "at": run["ended"]})
    events.sort(key=lambda event: (event["at"], event["what"] == "ended"), reverse=True)
    return {"events": events[:EVENTS], "cut": events[EVENTS - 1]["at"] if len(events) > EVENTS else ""}


def _runs(found: dict[str, Any]) -> dict[str, Any]:
    named = _events(
        found["runs"], lambda run: (run["run_id"], f"#/runs/{quote(run['run_id'], safe='', errors='replace')}")
    )
    return {"untimed": found["untimed"], "unread": found["unread"], **named}


def _stability(found: dict[str, Any]) -> dict[str, Any]:
    """Return one row per declared domain, the worst first, and how many datasets declare none.

    ``open_alerts`` is a floor when ``uncounted`` datasets came with no number.
    """
    domains: dict[str, dict[str, Any]] = {}
    for dataset in found["datasets"]:
        if not dataset["domain"]:
            continue
        row = domains.setdefault(dataset["domain"], {
            "domain": dataset["domain"], "datasets": 0, "critical": 0, "attention": 0, "unknown": 0, "ok": 0,
            "open_alerts": 0, "uncounted": 0,
        })  # fmt: skip
        row["datasets"] += 1
        row[dataset["state"]] += 1
        row["open_alerts"] += dataset["open_alerts"] or 0
        row["uncounted"] += dataset["open_alerts"] is None
    rows = [
        {**row, "state": heaviest([s for s in ("critical", "attention", "unknown", "ok") if row[s]])}
        for row in domains.values()
    ]
    worst = ("critical", "attention", "unknown", "ok")
    rows.sort(key=lambda r: (worst.index(r["state"]), *(-r[s] for s in worst[:3]), r["domain"].lower()))
    return {
        "domains": rows, "undeclared": sum(not d["domain"] for d in found["datasets"]),
        "alerts_unread": found["alerts_unread"],
    }  # fmt: skip


PANEL = Home()

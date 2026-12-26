"""The ``tasks`` panel: the project's specs as a board, one spec, one epic and what waits for a decision.

Everything comes from a :class:`bricksmith.portal.work.WorkSource`: the project's quenching launcher when it has one,
else the read-only store branch. The panel never parses the store itself and never holds the truth: a write is one CLI
verb the store accepts or refuses. A drag on the board changes rank only; the stage stays derived. A rank write carries
the board ``version`` it was made on, and a board that moved since answers ``409``. An approval carries the ``version``
of the text its page showed, so only the page of a spec approves: a list shows no text. Every form carries a
``form_key``, and a form sent twice is written once.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.app.guards import Refused
from bricksmith.portal.panel import NOT_READ, Action, InboxItem, Link, Panel, Partial, Summary
from bricksmith.portal.work import days
from bricksmith.portal.work.approval import AGENT, COMMAND, text_version
from bricksmith.portal.work.forms import MAX_KEY, Forms
from bricksmith.portal.work.health import blocked, epic_health, kind_of, specs_word
from bricksmith.portal.work.models import Schedule
from bricksmith.portal.work.refusals import refuse_in_app, refuse_read, refuse_write, writes_off
from bricksmith.portal.work.source import WorkError, WorkUnknownError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import date

    from bricksmith.portal.panel import PortalContext, Read, Run
    from bricksmith.portal.work.models import SpecSummary
    from bricksmith.portal.work.source import WorkSource

#: The derived stages of an open spec, in board order; any other stage gets a column after these.
STAGES = ("captured", "proposed", "designed", "ready", "approved", "executing", "blocked")
#: The spec sections in the order the spec view shows them; any other heading follows.
SECTIONS = (
    "Problem", "Proposal", "Out of Scope", "Impact", "Validation", "Design", "Alternatives Considered",
    "Open Decisions", "Risks", "Tasks", "Handoff", "Discoveries", "Outcome",
)  # fmt: skip
CQ = "cq specs"
MAX_TITLE = 200
MAX_TEXT = 20_000
STORE_BRANCH = "quenching"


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


def _version(specs: list[SpecSummary]) -> str:
    """Return a short hash of the open specs' ``(id, rank)`` pairs: what a rank write must still find."""
    pairs = sorted((s.id, s.rank if s.rank is not None else -1) for s in specs)
    return hashlib.sha256(repr(pairs).encode()).hexdigest()[:16]


def _text(body: Mapping[str, Any], name: str, limit: int) -> str:
    value = body.get(name)
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        raise Refused(422, f"{name} is required")
    if len(text) > limit:
        raise Refused(422, f"{name} is longer than {limit} characters")
    return text


_SPEC_REF = re.compile(r"^(?:[0-9]{1,18}|[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}#[0-9]{1,18})$")


def _spec_ref(value: object, name: str = "id") -> str:
    """Return a spec id (digits, or ``owner/repo#digits``) and refuse anything that could read as a CLI option."""
    text = value.strip().lstrip("#") if isinstance(value, str) else ""
    if not text:
        raise Refused(422, f"{name} is required")
    if not _SPEC_REF.match(text):
        raise Refused(422, f"{name} is not a valid spec id")
    return text


def _bullets(body: str) -> list[str]:
    return [line[2:].strip() for line in body.splitlines() if line.startswith("- ") and line[2:].strip()]


def _record(records: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    value = records.get(name)
    return value if isinstance(value, dict) else {}


#: Where each known host shows one commit of a repository.
_COMMIT_PAGES = {
    "github.com": "https://github.com/{path}/commit/",
    "gitlab.com": "https://gitlab.com/{path}/-/commit/",
    "bitbucket.org": "https://bitbucket.org/{path}/commits/",
}
_REMOTE = re.compile(
    r"^(?:(?:https?|ssh|git)://(?:[^/]*@)?(?P<host>[^/:@]+)(?::\d+)?/|(?:[^@/:]+@)?(?P<scp>[^/:@]+):)"
    r"(?P<path>[\w.-]+/[\w./-]+?)(?:\.git)?/?$"
)


def _commit_page(project: Path) -> str:
    """Return the address a commit's sha is appended to, from ``origin``, or ``""`` when its host is not known.

    Only the host and the path of the remote are kept, never a user or a token written in it.
    """
    try:
        done = subprocess.run(  # noqa: S603 - fixed git argv, no shell
            ["git", "-C", str(project), "remote", "get-url", "origin"],  # noqa: S607
            capture_output=True, text=True, timeout=10, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return ""
    found = _REMOTE.match(done.stdout.strip()) if done.returncode == 0 else None
    page = _COMMIT_PAGES.get((found["host"] or found["scp"]).lower()) if found else None
    return page.format(path=found["path"]) if found and page else ""


def _uncounted(specs: list[SpecSummary]) -> dict[str, Any]:
    """Return how many open specs had their tasks not read, and why, or ``{}`` when all were."""
    missed = [s for s in specs if s.tasks_unread]
    return {"tasks_unread": {"count": len(missed), "reason": missed[0].tasks_unread}} if missed else {}


def _started(spec: SpecSummary) -> bool:
    """Tell whether a spec is in execution: its stage says so, or a task is checked or blocked."""
    return spec.stage in ("executing", "blocked", "built") or bool(spec.checked or spec.blocked)


def _ready(members: list[dict[str, Any]], said: int) -> dict[str, Any]:
    """Return how many members are ready to start, never counting one that is dropped or was not read.

    ``said`` is the work source's figure. It stands when the members bear it out; a lower one stands too, as the
    source also knows what a human step holds. A higher one counts a member that is not ready: the members are
    counted instead, as a floor.
    """
    candidates = [
        m for m in members
        if m["kind"] in ("open", "building") and not m["waiting_on"] and m["status"] not in ("not-ready", "waiting")
    ]  # fmt: skip
    known = sum(1 for m in candidates if not m["tasks_unread"])
    partial = said > known or known < len(candidates) or any(m["kind"] == "unread" for m in members)
    return {"ready": min(said, known), **({"ready_partial": True} if partial else {})}


def _local_only(run: Run) -> Run:
    """Return ``run`` behind the App-mode refusal."""

    def guarded(ctx: PortalContext, body: Mapping[str, Any]) -> Any:  # noqa: ANN401 - the panel's JSON
        refuse_in_app(ctx)
        return run(ctx, body)

    return guarded


def _http(value: object) -> str:
    text = str(value or "")
    return text if text.startswith(("https://", "http://")) else ""


class Tasks(Panel):
    """The project's specs: board, spec, epic and decide views over a work source."""

    id = "tasks"
    title = "Tasks"
    section = "work"
    order = 20
    icon = "board"
    links = (Link("new", "New task", "plus", create=True), Link("", "Board", "board"))
    screen = Path(__file__).parent.parent / "static" / "screens" / "tasks.js"
    source = "quenching spec store"
    cli = f"{CQ} rank --json"

    def __init__(self, source: WorkSource | None = None, today: Callable[[], date] | None = None) -> None:
        """Use ``source`` and ``today`` (tests), or the project's work source, opened on first use, and the clock."""
        self._source = source
        self._today = today or days.today
        self._opened: dict[Path, WorkSource] = {}
        self._forms = Forms()

    # -- plumbing -----------------------------------------------------------------------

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

    def describe(self, ctx: PortalContext) -> dict[str, Any]:
        """Return the declaration; in a Databricks App this panel offers no write and no "New task"."""
        found = super().describe(ctx)
        if writes_off(ctx):
            found["writes"] = []
            found["links"] = [link for link in found["links"] if not link["create"]]
        return found

    def version(self, ctx: PortalContext) -> str:
        """Return the store branch's sha, so the read cache refreshes when the store moves."""
        return _store_sha(ctx.project)

    def _rights(self, ctx: PortalContext, spec_id: str = "<id>") -> dict[str, Any]:
        """Return what the caller may write; where an agent runs the portal, how a person approves ``spec_id``."""
        from bricksmith.portal.work.gitstore import GitStoreSource  # noqa: PLC0415 - loaded where used

        fallback = isinstance(self.work(ctx), GitStoreSource)
        off = writes_off(ctx)
        writable = not off and not ctx.extras.get("read_only") and not fallback and ctx.role != "viewer"
        store = "store branch (read-only)" if fallback else "quenching launcher"
        approver = writable and ctx.role in (None, "approver")
        agent = approver and bool(self.work(ctx).agent_run())
        return {
            "writable": writable,
            "can_approve": approver and not agent,
            **({"approve_how": AGENT, "approve_cli": COMMAND.format(spec=spec_id)} if agent else {}),
            "store": off or store,
            **({"writes_off": off} if off else {}),
        }

    def _open(self, ctx: PortalContext) -> list[SpecSummary]:
        specs = ctx.answers.run(self.id, ctx.identity, lambda: self.work(ctx).specs())  # kept for the search
        return [s for s in specs if s.phase == "plans"]

    def _open_tasks(self, ctx: PortalContext) -> list[SpecSummary]:
        """Return the open specs that are not epics, the ones the board shows."""
        return [s for s in self._open(ctx) if not s.is_epic]

    def _waiting(self, ctx: PortalContext) -> list[dict[str, Any]]:
        titles = {s.id: s.title for s in self._open(ctx)}
        epics = {s.id for s in self._open(ctx) if s.is_epic}
        return [
            {"spec": w.spec, "title": titles.get(w.spec, ""), "kind": w.kind, "reason": w.reason}
            for w in self.work(ctx).waiting()
            if w.spec not in epics
        ]

    def _waits(self, ctx: PortalContext) -> dict[str, dict[str, str]]:
        """Return what waits for a person by spec id: the kind (``approval`` or ``decision``) and the reason."""
        return {w.spec: {"kind": w.kind, "reason": w.reason} for w in self.work(ctx).waiting()}

    # -- summary and inbox --------------------------------------------------------------

    def summary(self, ctx: PortalContext) -> Summary:
        """Count the open specs and what waits for a person."""
        waiting = self._waiting(ctx)
        specs = self._open_tasks(ctx)
        missed = _uncounted(specs).get("tasks_unread")
        count = len(waiting)
        if not missed:
            text = f"{len(specs)} open · {count} waiting for a decision"
            return Summary("attention" if count else "ok", count, text, self.source)
        said = f"at least {count} waiting for a decision" if count else "decisions not all known"
        text = f"{len(specs)} open · {said} · tasks of {specs_word(missed['count'])} not read"
        return Summary("attention" if count else "unknown", count, text, self.source, partial=True)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        """List the approvals and decisions waiting, each opening its spec, and one item when tasks were not read."""
        items = [
            InboxItem(
                self.id,
                f"{w['kind']}-{w['spec']}",
                f"#{w['spec']} {w['title']}: {w['reason']}".strip(),
                href=f"#/tasks/spec:{w['spec']}",
                kind=w["kind"],
                role="approver" if w["kind"] == "approval" else "viewer",
            )
            for w in self._waiting(ctx)
        ]
        if missed := _uncounted(self._open_tasks(ctx)).get("tasks_unread"):
            said = f"Tasks: blocked tasks of {specs_word(missed['count'])} not read"
            items.append(InboxItem(self.id, "unread-tasks", said, "unknown", "#/tasks", "", NOT_READ))
        return items

    # -- reads --------------------------------------------------------------------------

    def reads(self) -> Mapping[str, Read]:
        """Return the board, one spec, the epics, one epic and the decisions waiting."""
        return {"board": self.board, "spec": self.spec, "epics": self.epics, "epic": self.epic, "decide": self.decide}

    def board(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Return the open specs as stage columns in rank order, filtered by ``epic``, ``tag`` and ``q``."""
        work = self.work(ctx)
        everything = self._open(ctx)
        specs = [s for s in everything if not s.is_epic]
        epic, tag, text = query.get("epic", ""), query.get("tag", ""), query.get("q", "").strip().lower()
        waiting_on: dict[str, tuple[str, ...]] = {}
        if epic:
            try:
                members = work.epic(epic).members
            except Exception as error:  # noqa: BLE001 - mapped to the refusal the screen shows
                refuse_read(error)
            # a dropped member waits for nothing any more
            waiting_on = {m.spec: () if kind_of(m) == "dropped" else m.waiting_on for m in members if m.spec}
            specs = [s for s in specs if s.id in waiting_on]
        if tag:
            specs = [s for s in specs if tag in s.tags]
        if text:
            specs = [s for s in specs if text in s.title.lower() or text in (s.id, f"#{s.id}")]
        stages = list(STAGES) + sorted({s.stage or "unknown" for s in specs} - set(STAGES))
        waits = self._waits(ctx)
        ordered = sorted(specs, key=lambda s: (s.rank is None, s.rank or 0, s.id))
        missed = _uncounted([s for s in everything if not s.is_epic])
        columns = [
            {
                "stage": stage,
                "cards": [self._card(s, waiting_on, waits) for s in ordered if (s.stage or "unknown") == stage],
            }
            for stage in stages
        ]
        return (Partial if missed else dict)({
            "columns": columns,
            **missed,
            "total": len([s for s in everything if not s.is_epic]),
            "shown": len(specs),
            "epics": [{"id": s.id, "title": s.title} for s in everything if s.is_epic],
            "tags": sorted({t for s in everything for t in s.tags}),
            "filters": {"epic": epic, "tag": tag, "q": query.get("q", "")},
            "version": _version(everything),
            "cli": f"{CQ} rank --json",
            **self._rights(ctx),
        })  # fmt: skip

    @staticmethod
    def _card(
        spec: SpecSummary, waiting_on: Mapping[str, tuple[str, ...]], waits: Mapping[str, dict[str, str]]
    ) -> dict[str, Any]:
        after = list(waiting_on.get(spec.id, ()))
        progress = None
        if _started(spec):
            progress = None if spec.checked is None else {"done": spec.checked, "total": spec.total}
        return {
            "id": spec.id, "title": spec.title, "stage": spec.stage or "unknown", "rank": spec.rank,
            "complexity": spec.complexity, "epic": spec.epic, "assignee": spec.assignee, "tags": list(spec.tags),
            "claimed": spec.claim, "blocked": spec.stage == "blocked" or bool(spec.blocked) or bool(after),
            "waiting_on": after, "age_days": spec.age_days, "started": _started(spec), "progress": progress,
            "blocked_tasks": spec.blocked, "tasks_unread": spec.tasks_unread,
            "approved": "spec:approved" in spec.records, "waits": waits.get(spec.id),
        }  # fmt: skip

    def spec(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Return one spec: sections with their markdown, tasks, discoveries, decisions, records and links."""
        spec_id = _spec_ref(query.get("id"))
        try:
            detail = self.work(ctx).spec(spec_id)
            everything, waits = self._open(ctx), self._waits(ctx)
        except Exception as error:  # noqa: BLE001 - mapped to the refusal the screen shows
            refuse_read(error)
        order = [h for h in SECTIONS if h in detail.sections or h in detail.bodies]
        order += [h for h in [*detail.sections, *detail.bodies] if h not in order and h not in SECTIONS]
        found = detail.bodies.get("Discoveries", "")
        records = dict(detail.record_values)
        branch, pr = _record(records, "branch"), _record(records, "pr")
        summary = detail.summary
        row = next((s for s in everything if s.id == summary.id), summary)
        ranked = sorted((s.rank, s.id) for s in everything if s.rank is not None and not s.is_epic)
        place = next((i for i, (_, found_id) in enumerate(ranked, 1) if found_id == row.id), None)
        stuck = sum(1 for t in detail.tasks if t.blocked) if not row.is_epic else 0
        waiting = waits.get(summary.id)
        if stuck and not waiting and summary.phase == "plans":
            waiting = {"kind": "decision", "reason": "blocked and needs a decision"}
        return (Partial if detail.unread or detail.commits_unread else dict)({
            "id": summary.id, "title": summary.title, "stage": summary.stage, "phase": summary.phase,
            "complexity": summary.complexity, "assignee": summary.assignee, "claimed": summary.claim,
            "tags": list(summary.tags), "ready": detail.ready, "missing": list(detail.missing),
            "approved": detail.approved, "version": text_version(detail), "waits": waiting, "is_epic": row.is_epic,
            "blocked": summary.stage == "blocked" or bool(stuck), "blocked_tasks": stuck,
            "commits_unread": detail.commits_unread, "commit_page": _commit_page(ctx.project),
            "epic": {"id": row.epic, "title": next((s.title for s in everything if s.id == row.epic), "")}
            if row.epic else None,
            "place": {"at": place, "of": len(ranked)} if place else None,
            "sections": [
                {"heading": h, "state": "unread" if h in detail.unread else detail.sections.get(h, "filled"),
                 "body": detail.bodies.get(h, ""), **({"reason": detail.unread[h]} if h in detail.unread else {})}
                for h in dict.fromkeys(order) if h != "Discoveries"
            ],
            "discoveries_unread": detail.unread.get("Discoveries", ""),
            "tasks": [{"checked": t.checked, "text": t.text, **({"blocked": True} if t.blocked else {}),
                       **({"commit": t.commit} if t.commit else {})}
                      for t in detail.tasks],
            "discoveries": [d for d in _bullets(found) if not d.startswith("decision:")],
            "decisions": [d.removeprefix("decision:").strip() for d in _bullets(found) if d.startswith("decision:")],
            "records": records,
            "links": {
                "branch": str(branch.get("work") or ""), "base": str(branch.get("base") or ""),
                "pr": _http(pr.get("url")), "pr_number": str(pr.get("number") or ""),
            },
            "cli": f"{CQ} show {summary.id} --json",
            **self._rights(ctx, summary.id),
        })  # fmt: skip

    def epics(self, ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
        """Return the specs that compose others."""
        found = self.work(ctx).epics()
        return {
            "epics": [{"id": e.id, "title": e.title, "stage": e.stage, "phase": e.phase} for e in found],
            "cli": f"{CQ} list --json",
        }

    def epic(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Return one epic: its verdict, waves, members with stage and progress, ``after`` edges and blocked members.

        A schedule that fails takes only the verdict on the dates with it: the members were read, and stay.
        """
        from bricksmith.portal.work.source import WorkError, code_of  # noqa: PLC0415 - loaded where used

        epic_id = _spec_ref(query.get("id"))
        try:
            found = self.work(ctx).epic(epic_id)
            waits = self._waits(ctx)
        except Exception as error:  # noqa: BLE001 - mapped to the refusal the screen shows
            refuse_read(error)
        members = [
            {
                "label": m.label,
                "title": m.title,
                "spec": m.spec,
                "group": m.group,
                "status": m.status,
                "stage": m.stage,
                "after": list(m.after),
                "waiting_on": list(m.waiting_on),
                "blocked": blocked(m),
                "done": m.status == "done",
                "kind": kind_of(m),
                "waits": waits.get(m.spec) if m.spec else None,
                "checked": m.checked,
                "total": m.total,
                "age_days": m.age_days,
                "tasks_unread": m.tasks_unread,
            }
            for m in found.members
        ]
        # A closed or dropped member is not among the open specs: its boxes are one more read, taken only here.
        closed = [m["spec"] for m in members if m["spec"] and m["total"] is None and m["kind"] in ("done", "dropped")]
        if closed:
            try:
                counted = self.work(ctx).tasks_of(closed)
            except WorkError:
                counted = {}
            for m in members:
                if m["spec"] in closed:
                    found_counts = counted.get(m["spec"])
                    if found_counts is None:
                        m["tasks_unread"] = "its tasks were not read"
                    else:
                        m.update(checked=found_counts["checked"], total=found_counts["total"])
        failed = ""
        try:
            schedule = self.work(ctx).schedule()
        except WorkError as error:
            failed = f"dates could not be read ({code_of(error)})"
            schedule = Schedule(unread=failed)
        # Counted from the members: launchers differ on whether `progress` holds the dropped and unread ones.
        progress = found.progress
        kinds = [m["kind"] for m in members]
        gone = {m["label"] for m in members if m["kind"] == "dropped"}
        dropped = len(gone)
        unchecked = sum(1 for m in members if m["tasks_unread"] and m["kind"] in ("open", "building", "unmerged"))
        partial = failed or "unread" in kinds or any(m["tasks_unread"] for m in members)
        return (Partial if partial else dict)({
            "id": found.summary.id, "title": found.summary.title, "stage": found.summary.stage,
            "health": epic_health(found.summary.id, found.members, schedule, self._today()),
            "waves": list(found.groups), "members": members,
            "edges": [{"from": a, "to": m["label"]} for m in members for a in m["after"]],
            "progress": {"done": progress.done, "total": len(members) - dropped, "blocked": kinds.count("blocked"),
                         **_ready(members, progress.ready), "dropped": dropped, "unread": kinds.count("unread"),
                         **({"unchecked": unchecked} if unchecked else {})},
            "critical_path": [label for label in found.critical_path if label not in gone],
            "cli": f"{CQ} status {found.summary.id} --json",
        })  # fmt: skip

    def decide(self, ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
        """Return what waits for a person, each with the actions it allows."""
        items = [
            {**w, "actions": ["approve", "note"] if w["kind"] == "approval" else ["note"]} for w in self._waiting(ctx)
        ]
        missed = _uncounted(self._open_tasks(ctx))
        answer = {"items": items, **missed, "cli": f"{CQ} rank --json", **self._rights(ctx)}
        return Partial(answer) if missed else answer

    # -- writes -------------------------------------------------------------------------

    def writes(self) -> Mapping[str, Action]:
        """Rank, capture and note need an operator; approve needs an approver. A Databricks App refuses them all."""
        actions = {
            "rank": Action(self.rank),
            "capture": Action(self.capture),
            "note": Action(self.note),
            "approve": Action(self.approve, role="approver"),
        }
        return {name: Action(_local_only(self._once(name, a.run)), a.role) for name, a in actions.items()}

    def _once(self, name: str, run: Run) -> Run:
        """Return ``run`` made to write once for each ``form_key``: the same key again gets the first answer."""

        def keyed(ctx: PortalContext, body: Mapping[str, Any]) -> Any:  # noqa: ANN401 - the panel's JSON
            key = body.get("form_key")
            if key is None:
                return run(ctx, body)
            if not isinstance(key, str) or not 0 < len(key) <= MAX_KEY:
                raise Refused(422, f"form_key is a text of 1 to {MAX_KEY} characters")

            def write() -> Any:  # noqa: ANN401 - the panel's JSON
                try:
                    return run(ctx, body)
                except Refused as refused:
                    if isinstance(refused.__cause__, WorkUnknownError):
                        raise refused.__cause__ from None
                    raise

            sent = {k: v for k, v in body.items() if k != "form_key"}
            try:
                return self._forms.once((ctx.project, ctx.identity, name, key), sent, write)
            except WorkError as error:
                refuse_write(error)

        return keyed

    def _writable(self, ctx: PortalContext) -> WorkSource:
        rights = self._rights(ctx)
        if not rights["writable"]:
            raise Refused(403, f"writes are unavailable here ({rights['store']})")
        return self.work(ctx)

    def rank(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Move ``spec`` before or after another, refusing with 409 when the board moved since ``version``."""
        work = self._writable(ctx)
        spec_id = _spec_ref(body.get("spec"), "spec")
        before, after = body.get("before"), body.get("after")
        if (before is None) == (after is None):
            raise Refused(422, "give exactly one of before or after")
        if _version(self._open(ctx)) != body.get("version"):
            raise Refused(409, "the board changed since you loaded it; it was reloaded, try the move again")
        try:
            done = work.rank(spec_id, before=None if before is None else _spec_ref(before, "before"),
                             after=None if after is None else _spec_ref(after, "after"))  # fmt: skip
        except Exception as error:  # noqa: BLE001 - mapped to the refusal the screen shows
            refuse_write(error)
        return {"ok": done.ok, "spec": done.spec_id, "detail": dict(done.detail)}

    def capture(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Create a spec holding only its title and problem."""
        work = self._writable(ctx)
        title = _text(body, "title", MAX_TITLE)
        _text(body, "problem", MAX_TEXT)
        try:
            done = work.capture(" ".join(title.split()), str(body["problem"]))  # an indented first line is code
        except Exception as error:  # noqa: BLE001 - mapped to the refusal the screen shows
            refuse_write(error)
        return {"ok": done.ok, "spec": done.spec_id}

    def note(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Append one discovery line to ``spec``."""
        work = self._writable(ctx)
        spec_id, text = _spec_ref(body.get("spec"), "spec"), _text(body, "text", MAX_TEXT)
        try:
            done = work.note(spec_id, " ".join(text.split()))
        except Exception as error:  # noqa: BLE001 - mapped to the refusal the screen shows
            refuse_write(error)
        return {"ok": done.ok, "spec": done.spec_id}

    def approve(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Stamp the human approval of ``spec`` over the text of ``version``, the one its page showed."""
        work = self._writable(ctx)
        spec_id = _spec_ref(body.get("spec"), "spec")
        try:
            done = work.approve(spec_id, body.get("version"))
        except Exception as error:  # noqa: BLE001 - mapped to the refusal the screen shows
            refuse_write(error)
        return {"ok": done.ok, "spec": done.spec_id}


PANEL = Tasks()

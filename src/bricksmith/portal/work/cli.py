"""`QuenchingCliSource`: the project's own launcher, run with `--json`, is the contract."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from bricksmith.portal.reasons import one_line
from bricksmith.portal.work.days import age_of, day_of, start_of, today
from bricksmith.portal.work.health import NOT_KNOWN, day
from bricksmith.portal.work.models import (
    ActivityEvent,
    Deliveries,
    Delivery,
    Epic,
    EpicMember,
    Progress,
    Schedule,
    ScheduleNode,
    SpecDetail,
    SpecSummary,
    Task,
    WriteResult,
    as_str,
    claim_of,
    complexity_of,
    counts_in,
    first_person,
    tags_of,
    waiting_in,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from bricksmith.portal.work.models import WaitingItem

from bricksmith.portal.work.source import WorkConflictError, WorkError

CONTRACT = "management/v1"
CONFLICT_MARKERS = ("stale", "conflict", "write-once", "changed")
DEFAULT_TIMEOUT = 30.0
DEFAULT_OUTPUT_CAP = 8 * 1024 * 1024
DEFAULT_TTL = 5.0
#: How many archive events one read of the deliveries asks for; more than that and the answer says it was cut.
ACTIVITY_LIMIT = 5000
LAUNCHER_ENV = "QUENCHING_CQ"
#: The most ids one `status --specs` call takes.
STATUS_BATCH = 20
NOT_COUNTED = "the launcher did not count its tasks"
NO_COMMITS = "the launcher does not send the commits of the tasks"


def _why(error: WorkError) -> str:
    """Say why tasks were not counted by the refusal's code alone: its text may quote a configured value."""
    code = error.code if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", error.code) else "work-refused"
    return f"the launcher could not count them ({code})"


def resolve_launcher(root: Path, env: Mapping[str, str] | None = None) -> list[str] | None:
    """Return the argv prefix that runs the project's `cq`, or `None` when it has none.

    `QUENCHING_CQ` wins, then `.agents/quenching/bin/cq` (`cq.cmd` on Windows).
    A non-executable POSIX launcher script is run through the current interpreter.
    """
    env = os.environ if env is None else env
    override = env.get(LAUNCHER_ENV)
    if override:
        return [override]
    name = "cq.cmd" if os.name == "nt" else "cq"
    path = root / ".agents" / "quenching" / "bin" / name
    if not path.is_file():
        return None
    if os.name != "nt" and not os.access(path, os.X_OK):
        return [sys.executable, str(path)]
    return [str(path)]


def _fail(code: str, message: str = "", cause: BaseException | None = None) -> NoReturn:
    raise WorkError(code, message) from cause


def _age(row: Mapping[str, Any], service: object) -> int | None:
    """Count the age from the row's ``date``: the launcher's own is of the UTC day, kept only for a row without one."""
    sent = service.get("ageDays") if isinstance(service, dict) else None
    counted = age_of(row.get("date"))
    return counted if counted is not None else sent if isinstance(sent, int) else None


def _slug(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug[:60] or "spec"


class QuenchingCliSource:
    """Reads run read verbs; writes run the CLI verb so its refusal codes stay authoritative."""

    def __init__(  # noqa: PLR0913 - one keyword per tunable bound
        self,
        root: Path | str,
        *,
        launcher: Sequence[str] | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        output_cap: int = DEFAULT_OUTPUT_CAP,
        ttl: float = DEFAULT_TTL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Bind a project root to its launcher; `launcher=None` resolves it, refusing when absent."""
        self.root = Path(root)
        resolved = list(launcher) if launcher is not None else resolve_launcher(self.root)
        if resolved is None:
            _fail("work-no-launcher", f"no quenching launcher under {self.root}")
        self.launcher = resolved
        self.timeout = timeout
        self.output_cap = output_cap
        self.ttl = ttl
        self._clock = clock
        self._cache: dict[tuple[str, ...], tuple[float, str | None, Any]] = {}
        self._dropped = 0  # how many times the cache was dropped: an answer asked before a drop is not kept
        self._last = threading.local()  # reads run side by side: each thread keeps its own stderr

    # -- plumbing -----------------------------------------------------------------------

    def _store_ref(self) -> str | None:
        for ref in ("refs/heads/quenching", "refs/remotes/origin/quenching"):
            try:
                done = subprocess.run(  # noqa: S603
                    ["git", "-C", str(self.root), "rev-parse", "--verify", "--quiet", ref],  # noqa: S607 - fixed git argv, no shell
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                return None
            if done.returncode == 0:
                return done.stdout.strip()
        return None

    def _run(self, args: Sequence[str], stdin: str | None = None) -> tuple[int, Any]:
        argv = [*self.launcher, "--root", str(self.root), "specs", *args]
        try:
            done = subprocess.run(  # noqa: S603 - argv list from the resolved launcher, no shell
                argv,
                input=stdin,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            _fail("work-timeout", f"launcher exceeded {self.timeout}s", cause=exc)
        except OSError as exc:
            _fail("work-launcher-failed", str(exc), cause=exc)
        if len(done.stdout) > self.output_cap:
            _fail("work-output-too-large", f"more than {self.output_cap} bytes")
        self._last.stderr = done.stderr.strip()[-300:]
        try:
            payload = json.loads(done.stdout) if done.stdout.strip() else None
        except ValueError as exc:
            _fail("work-bad-json", done.stderr.strip()[:200], cause=exc)
        return done.returncode, payload

    def _check_envelope(self, payload: object) -> None:
        if not isinstance(payload, dict):
            _fail("work-bad-json", "expected an object")
        schema = payload.get("schema")
        if schema is None:
            return  # verbs without --contract carry no envelope
        major = str(payload.get("version", "")).split(".")[0]
        if schema != CONTRACT or major != "1":
            _fail("work-contract-version", f"unsupported {schema} {payload.get('version')}")

    def forget(self) -> None:
        """Drop every answer kept, and those still on their way: the next read asks the launcher."""
        self._dropped += 1
        self._cache.clear()

    def _read(self, args: Sequence[str], *, contract: bool = True) -> dict[str, Any]:
        full = [*args, "--json", *(("--contract", CONTRACT) if contract else ())]
        key = tuple(full)
        ref = self._store_ref()
        hit = self._cache.get(key)
        if hit is not None and self._clock() - hit[0] < self.ttl and hit[1] == ref:
            return hit[2]
        dropped = self._dropped
        code, payload = self._run(full)
        if payload is None or (isinstance(payload, dict) and payload.get("ok") is False):
            raise self._refusal(code, payload or {"message": getattr(self._last, "stderr", "")})
        self._check_envelope(payload)
        if dropped == self._dropped:
            self._cache[key] = (self._clock(), ref, payload)
        return payload

    @staticmethod
    def _refusal(code: int, payload: object) -> WorkError:
        data = payload if isinstance(payload, dict) else {}
        refusal = str(data.get("code") or f"work-exit-{code}")
        message = str(data.get("message") or "")
        cls = WorkConflictError if any(m in refusal for m in CONFLICT_MARKERS) else WorkError
        return cls(refusal, message)

    def _write(self, args: Sequence[str], stdin: str | None = None) -> dict[str, Any]:
        code, payload = self._run([*args, "--json"], stdin)
        self.forget()
        if code != 0 or payload is None or payload.get("ok") is False:
            raise self._refusal(code, payload)
        return payload

    # -- reads --------------------------------------------------------------------------

    @staticmethod
    def _summary(
        row: Mapping[str, Any], ranks: Mapping[str, Mapping[str, Any]], counted: Mapping[str, Mapping[str, int] | str]
    ) -> SpecSummary:
        spec_id = str(row["id"])
        ranked = ranks.get(spec_id, {})
        found = counted.get(spec_id, NOT_COUNTED)
        counts: Mapping[str, int] = {} if isinstance(found, str) else found
        return SpecSummary(
            id=spec_id,
            title=str(row.get("title") or ranked.get("title") or ""),
            phase=str(row.get("phase", "plans")),
            stage=as_str(ranked.get("stage") or row.get("stage")),
            epic=as_str(row.get("epic")),
            is_epic="epic" in (row.get("workItemType"), row.get("level")),
            records=tuple(f"spec:{name}" for name, value in (row.get("records") or {}).items() if value),
            rank=ranked.get("rank"),
            claim=claim_of(row),
            complexity=complexity_of(ranked) or complexity_of(row),
            assignee=first_person(row) or first_person(ranked),
            tags=tags_of(row),
            owner=as_str(row.get("owner") or ranked.get("owner")),
            team=as_str(ranked.get("team") or row.get("team")),
            age_days=_age(row, ranked.get("service")),
            checked=counts.get("checked"),
            total=counts.get("total"),
            blocked=counts.get("blocked"),
            tasks_unread=found if isinstance(found, str) else "",
        )

    def _ranks(self) -> dict[str, Mapping[str, Any]]:
        payload = self._read(["rank"])
        return {str(r["id"]): r for r in payload.get("specs", [])}

    def _batch(self, ids: Sequence[str]) -> dict[str, Mapping[str, int] | str]:
        """Count the boxes of at most ``STATUS_BATCH`` specs in one call: the counts, or why there are none."""
        try:
            data = self._read(["status", "--specs", ",".join(ids)])
        except WorkError as error:
            return dict.fromkeys(ids, _why(error))
        found: dict[str, Mapping[str, int] | str] = dict.fromkeys(ids, NOT_COUNTED)
        for row in data.get("specs", []):
            tasks = row.get("tasks")
            if isinstance(tasks, dict) and all(isinstance(tasks.get(k), int) for k in ("checked", "total", "blocked")):
                found[str(row.get("id"))] = {k: tasks[k] for k in ("checked", "total", "blocked")}
        return found

    def _counted(self, ids: Sequence[str]) -> dict[str, Mapping[str, int] | str]:
        """Count the boxes of ``ids``, the calls side by side; an id that is not a number is never sent."""
        asked = [i for i in ids if i.isdigit()]
        batches = [asked[n : n + STATUS_BATCH] for n in range(0, len(asked), STATUS_BATCH)]
        if not batches:
            return {}
        with ThreadPoolExecutor(max_workers=len(batches)) as pool:
            return {spec: counts for found in pool.map(self._batch, batches) for spec, counts in found.items()}

    def tasks_of(self, spec_ids: Sequence[str]) -> dict[str, Mapping[str, int] | None]:
        """Count the boxes of each spec, archived ones too."""
        counted = self._counted(list(spec_ids))
        return {i: None if isinstance(found := counted.get(i, NOT_COUNTED), str) else found for i in spec_ids}

    def specs(self) -> list[SpecSummary]:
        """List every open spec with its rank and stage from the ranking, its age and the counts of its boxes.

        The full listing is read because the lean one and the ranking send no ``date``.
        """
        with ThreadPoolExecutor(max_workers=1) as pool:
            listing = pool.submit(self._read, ["list", "--full"])
            ranks = self._ranks()
            counted = self._counted(list(ranks))  # the ranking holds the open specs
            rows = listing.result().get("specs", [])
        counted |= self._counted([str(r["id"]) for r in rows if str(r["id"]) not in ranks])
        return [self._summary(r, ranks, counted) for r in rows]

    def spec(self, spec_id: str) -> SpecDetail:
        """Read one spec with its section states and tasks."""
        data = self._read(["status", str(spec_id)])
        records = data.get("records") or {}
        counted = data.get("tasks")
        listed = counted.get("commits") if isinstance(counted, dict) else None
        commits = {str(t.get("id")): str(t.get("commit") or "") for t in listed or ()}
        summary = SpecSummary(
            id=str(data["id"]),
            title=str(data.get("title", "")),
            phase=str(data.get("phase", "plans")),
            stage=as_str(data.get("stage")),
            records=tuple(k for k, v in records.items() if v),
            claim=claim_of(data),
            complexity=complexity_of(records),
            assignee=first_person(data),
            tags=tags_of(data),
            owner=as_str(data.get("owner")),
            team=as_str(data.get("team")),
            age_days=_age(data, data.get("service")),
        )
        shown = self._read(["show", str(spec_id)], contract=False)
        ready = data.get("ready") or {}
        headings = [str(s["heading"]) for s in data.get("sections", []) if s.get("state") == "filled"]
        bodies, unread = self._bodies(str(spec_id), headings)
        tasks = tuple(
            Task(
                checked=str(t.get("state", " ")).strip().lower() == "x",
                text=str(t.get("text", "")),
                blocked=str(t.get("state", " ")).strip() == "!",
                commit=commits.get(str(t.get("id")), ""),
            )
            for t in shown.get("tasks", [])
        )
        counted = counts_in(tasks)
        return SpecDetail(
            summary=replace(summary, checked=counted["checked"], total=counted["total"], blocked=counted["blocked"]),
            sections={s["heading"]: s["state"] for s in data.get("sections", [])},
            tasks=tasks,
            ready=bool(ready.get("ok")),
            missing=tuple(str(m) for m in ready.get("missing", [])),
            approved=bool(records.get("approved")),
            bodies=bodies,
            record_values={k: v for k, v in records.items() if v},
            unread=unread,
            commits_unread=NO_COMMITS if listed is None and tasks else "",
        )

    def _bodies(self, spec_id: str, headings: Sequence[str]) -> tuple[dict[str, str], dict[str, str]]:
        """Read the filled sections' markdown in one call; return it and the reason of each section left unread."""
        if not headings:
            return {}, {}
        reason = "the launcher did not answer this section"
        try:
            data = self._read(["section", spec_id, ",".join(headings)], contract=False)
        except WorkError as error:
            data, reason = {}, one_line(str(error))
        bodies = {str(s["heading"]): str(s.get("body") or "").strip() for s in data.get("sections", [])}
        return bodies, {h: reason for h in headings if not bodies.get(h)}

    def epics(self) -> list[SpecSummary]:
        """List the specs that compose others."""
        return [s for s in self.specs() if s.is_epic]

    def epic(self, spec_id: str) -> Epic:
        """Read one composite with its members."""
        data = self._read(["status", str(spec_id)])
        comp = data.get("composition")
        if not comp:
            _fail("work-not-epic", f"spec {spec_id} lists no members")
        prog = comp.get("progress") or {}
        members = tuple(
            EpicMember(
                label=str(i["label"]),
                title=str(i.get("title", "")),
                spec=as_str(i.get("spec")),
                group=i.get("group"),
                status=as_str(i.get("status")),
                after=tuple(str(a) for a in i.get("after", [])),
                waiting_on=tuple(str(a) for a in i.get("waitingOn", [])),
                stage=as_str(i.get("stage")),
            )
            for i in comp.get("items", [])
        )
        members = self._with_tasks(members)
        return Epic(
            summary=SpecSummary(
                id=str(data["id"]),
                title=str(data.get("title", "")),
                phase=str(data.get("phase", "plans")),
                stage=as_str(data.get("stage")),
                is_epic=True,
                owner=as_str(data.get("owner")),
                team=as_str(data.get("team")),
            ),
            groups=tuple(str(g.get("title", "")) for g in comp.get("groups", [])),
            members=members,
            progress=Progress(
                done=int(prog.get("done", 0)),
                total=int(prog.get("total", 0)),
                blocked=int(prog.get("blocked", 0)),
                ready=int(prog.get("ready", 0)),
            ),
            critical_path=tuple(str(c) for c in comp.get("criticalPath") or ()),
        )

    def _with_tasks(self, members: tuple[EpicMember, ...]) -> tuple[EpicMember, ...]:
        """Add each open member's boxes and age, from the same reads as the board; a blocked box makes it blocked.

        A closed, dropped or unknown member is left as the composition sends it. An ``unmerged`` one is archived, so
        it is not among the open specs: its boxes are one more read.
        """
        try:
            found, failed = {s.id: s for s in self.specs()}, ""
        except WorkError as error:
            found, failed = {}, _why(error)
        counted = self.tasks_of([m.spec for m in members if m.status == "unmerged" and m.spec])
        out = []
        for member in members:
            if member.status == "unmerged" and member.spec:
                boxes = counted[member.spec]
                out.append(
                    replace(member, tasks_unread=failed or NOT_COUNTED)
                    if boxes is None
                    else replace(member, checked=boxes["checked"], total=boxes["total"])
                )
                continue
            if member.status in ("done", "dropped", *NOT_KNOWN) or not member.spec:
                out.append(member)
                continue
            spec = found.get(member.spec)
            if spec is None:  # not among the open specs: another store's, or the read failed
                out.append(replace(member, tasks_unread=failed or NOT_COUNTED))
                continue
            out.append(
                replace(
                    member,
                    status="blocked" if spec.blocked else member.status,
                    checked=spec.checked,
                    total=spec.total,
                    age_days=spec.age_days,
                    tasks_unread=spec.tasks_unread,
                )
            )
        return tuple(out)

    def schedule(self) -> Schedule:
        """Read the dates of every open spec, and the critical path.

        ``--all`` answers the specs without a dependency too, which the default leaves out. The path and the archived
        specs still come from the default: over the whole store the path would follow work closed long ago.
        """
        linked = self._read(["schedule"], contract=False)
        data = self._read(["schedule", "--all"], contract=False)
        path = tuple(str(c) for c in linked.get("criticalPath") or ())
        kept = {str(n.get("id")) for n in linked.get("nodes", [])}
        nodes = tuple(
            ScheduleNode(
                id=str(n.get("id")),
                start=as_str(n.get("start")),
                target=as_str(n.get("target")),
                end=as_str(n.get("end")),
                critical=str(n.get("id")) in path,
                title=str(n.get("title") or ""),
                phase=str(n.get("phase") or "plans"),
                depends_on=tuple(str(d) for d in n.get("dependsOn") or ()),
                slip_days=int(n.get("slipDays") or 0),
            )
            for n in data.get("nodes", [])
            if str(n.get("phase") or "plans") != "archive" or str(n.get("id")) in kept
        )
        return Schedule(nodes=nodes, critical_path=path)

    def waiting(self) -> list[WaitingItem]:
        """List what needs a person."""
        return waiting_in(self.specs())

    def activity(self) -> list[ActivityEvent]:
        """Read recent store events."""
        data = self._read(["activity"])
        return [
            ActivityEvent(
                id=str(e.get("id", "")),
                at=str(e.get("at", "")),
                kind=str(e.get("kind", "")),
                spec=str(e.get("spec", "")),
                actor=as_str(e.get("actor")),
                fields=tuple(str(f) for f in e.get("fields") or ()),
            )
            for e in data.get("events", [])
        ]

    def deliveries(self, since: str) -> Deliveries:
        """Read the archive events since the start of the day ``since`` and keep the specs that were closed as done.

        The events do not say how a spec was closed or when it was created, so one listing of the store answers both.
        """
        feed = self._read(["activity", "--since", start_of(since), "--kind", "archive", "--limit", str(ACTIVITY_LIMIT)])
        last: dict[str, str] = {}
        for event in feed.get("events", []):
            spec, at = str(event.get("spec", "")), str(event.get("at", ""))
            last[spec] = max(at, last.get(spec, ""))
        cut, skipped = bool(feed.get("omitted")), int(feed.get("skipped") or 0)
        if not last:
            return Deliveries(cut=cut, skipped=skipped)
        rows = {str(r["id"]): r for r in self._read(["list", "--phase", "all", "--full"]).get("specs", [])}
        items, untold = [], 0
        for spec, at in last.items():
            row = rows.get(spec)
            if row is None or row.get("unreadable"):
                untold += 1
            elif str(row.get("phase")) != "archive":
                continue  # restored since: not delivered
            elif row.get("outcome") == "done" and (delivered := day_of(at)):
                items.append(Delivery(spec, delivered, day(row.get("date")), tags_of(row)))
            elif row.get("outcome") != "abandoned":
                untold += 1
        return Deliveries(items=tuple(items), untold=untold, skipped=skipped, cut=cut)

    # -- writes -------------------------------------------------------------------------

    def capture(self, title: str, problem: str) -> WriteResult:
        """Create a spec holding a problem."""
        created = self._write(["new", _slug(title), "--title", title])
        spec_id = str(created["id"])
        self._write(["section", spec_id, "Problem", "--write"], stdin=problem.rstrip() + "\n")
        return WriteResult(ok=True, spec_id=spec_id, detail=created)

    def approve(self, spec_id: str) -> WriteResult:
        """Stamp the human approval once the ready gate is met."""
        detail = self.spec(spec_id)
        if not detail.ready:
            _fail("work-not-ready", "missing sections: " + (", ".join(detail.missing) or "unknown"))
        done = self._write(["record", str(spec_id), "approved", "--set", f"date={today()}", "--set", "by=human"])
        return WriteResult(ok=True, spec_id=str(spec_id), detail=done)

    def rank(self, spec_id: str, *, before: str | None = None, after: str | None = None) -> WriteResult:
        """Move a spec before or after another by rewriting priority levels."""
        if (before is None) == (after is None):
            _fail("work-bad-rank", "give exactly one of before or after")
        anchor = str(before if before is not None else after)
        sid = str(spec_id)
        self.forget()
        order = [str(r["id"]) for r in sorted(self._read(["rank"])["specs"], key=lambda r: r["rank"])]
        if sid not in order or anchor not in order:
            _fail("work-unknown-spec", f"{sid} or {anchor} is not in the ranking")
        if sid == anchor:
            _fail("work-bad-rank", "a spec cannot be ranked against itself")
        order.remove(sid)
        index = order.index(anchor) + (0 if before is not None else 1)
        order.insert(index, sid)
        changed: list[str] = []
        current = {str(r["id"]): r["rank"] for r in self._read(["rank"])["specs"]}
        for level, other in enumerate(order, 1):
            if current.get(other) != level:
                self._write(["record", other, "priority", "--set", f"level={level}"])
                changed.append(other)
        return WriteResult(ok=True, spec_id=sid, detail={"order": order, "changed": changed})

    def note(self, spec_id: str, text: str) -> WriteResult:
        """Append a discovery line to a spec."""
        done = self._write(["discover", str(spec_id), text])
        return WriteResult(ok=True, spec_id=str(spec_id), detail=done)

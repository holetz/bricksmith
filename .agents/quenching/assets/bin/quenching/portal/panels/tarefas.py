"""The `tarefas` panel: the project's specs as a board, one spec, the epics, one epic and what waits for a decision.

Ported from bricksmith (`src/bricksmith/portal/panels/tasks.py`). Bricksmith read the store through a subprocess
`cq specs ... --json` per request; here every read and write is the same verb run in this process through the
`portal.store` loan (`quenching.specs.store_loan.verb`), so a panel read answers what the verb answers and a refusal
keeps the verb's code. The panel never parses the store and never holds the truth: a write is one verb the store
accepts or refuses. A move on the board changes rank only (`priority.level`); the stage stays derived. A rank write
carries the board `version` it was made on, and a board that moved since answers `409`.
"""
from __future__ import annotations

import hashlib
import math
import re
from datetime import date, timedelta
from functools import partial
from typing import Any, Mapping

from quenching.common.dates import today
from quenching.common.lent import borrow
from quenching.portal.panel import Action, Event, InboxItem, Link, Metric, Panel, PortalContext, Refused, Summary
from quenching.portal.panels.reading import (LANES, age_days, compositions, lane, marked, membership, person_of,
                                             progress, wave_title)

STORE = "portal.store"
#: The derived stages of an open spec, in board order; any other stage gets a column after these.
STAGES = ("captured", "proposed", "designed", "ready", "approved", "executing", "blocked")
#: The spec sections in the order the spec view shows them; any other heading follows.
SECTIONS = (
    "Problem", "Proposal", "Out of Scope", "Impact", "Validation", "Design", "Alternatives Considered",
    "Open Decisions", "Risks", "Tasks", "Handoff", "Discoveries", "Outcome",
)
CQ = "cq specs"
MAX_TITLE = 200
MAX_TEXT = 20_000
#: A refusal code naming a write that lost a race: the page reloads and asks again.
CONFLICT_MARKERS = ("stale", "conflict", "write-once", "changed", "expected")
#: How far back the Concluída step looks, and how many of its cards carry their detail.
DONE_DAYS = 7
MAX_DONE = 10
MAX_TODAY = 7
#: The events of the store the home screen names; any other kind of write stays in `cq specs activity`.
_EVENTS = {"create": ("Spec capturada", "unknown"), "archive": ("Spec concluída", "ok"),
           "approved": ("Spec aprovada", "ok"), "branch": ("Construção iniciada", "running"),
           "pr": ("PR aberto", "running"), "merge": ("Mesclada", "ok"), "reviewed": ("Revisada", "running")}
_SPEC_REF = re.compile(r"^(?:[0-9]{1,18}|[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}#[0-9]{1,18})$")


def _version(rows: list[dict]) -> str:
    """A short hash of the open specs' `(id, rank)` pairs: what a rank write must still find."""
    pairs = sorted((str(r["id"]), r["rank"] if r.get("rank") is not None else -1) for r in rows)
    return hashlib.sha256(repr(pairs).encode()).hexdigest()[:16]


def _text(body: Mapping[str, Any], name: str, limit: int) -> str:
    value = body.get(name)
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        raise Refused(422, "sp-portal-bad-input", f"`{name}` is required")
    if len(text) > limit:
        raise Refused(422, "sp-portal-bad-input", f"`{name}` is longer than {limit} characters")
    return text


def _spec_ref(value: object, name: str = "id") -> str:
    """A spec id (digits, or `owner/repo#digits`); anything that could read as a CLI option refuses."""
    text = str(value).strip().lstrip("#") if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    if not text:
        raise Refused(422, "sp-portal-bad-input", f"`{name}` is required")
    if not _SPEC_REF.match(text):
        raise Refused(422, "sp-portal-bad-input", f"`{name}` is not a valid spec id")
    return text


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "spec"


def _bullets(body: str) -> list[str]:
    return [line[2:].strip() for line in body.splitlines() if line.startswith("- ") and line[2:].strip()]


def _record(records: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    value = records.get(name)
    return value if isinstance(value, dict) else {}


def _http(value: object) -> str:
    text = str(value or "")
    return text if text.startswith(("https://", "http://")) else ""


def _complexity(row: Mapping[str, Any]) -> str | None:
    priority = row.get("priority")
    value = priority.get("complexity") if isinstance(priority, dict) else None
    return None if value is None else str(value)


def _malformed(lines: object) -> list[dict[str, Any]]:
    """`[{line, text}]` of the task lines the grammar does not read, as the verbs report them."""
    return [{"line": int(m.get("line") or 0), "text": str(m.get("text", ""))}
            for m in lines or () if isinstance(m, dict)]


def _tags(row: Mapping[str, Any]) -> list[str]:
    tags = row.get("tags")
    if isinstance(tags, str):
        tags = tags.split(",")
    return [str(t).strip() for t in tags or () if str(t).strip()]


def _claimed(claim: object) -> str | None:
    """Who holds the spec's live reservation (`claims.reading`): the lease's label or holder. An
    expired or terminal lease is still read, with `live` false, and marks nothing."""
    if not isinstance(claim, Mapping) or not claim.get("live"):
        return None
    return str(claim.get("label") or claim.get("holder") or "") or None


#: The room left between two new levels, so the next move finds a free number.
GAP = 10


def _level(priority: object) -> float:
    """The `priority.level` the ranking sorts by; a spec with none sorts after every level."""
    try:
        return float(str(priority.get("level", "")).strip()) if isinstance(priority, dict) else math.inf
    except ValueError:
        return math.inf


def _group(row: Mapping[str, Any]) -> tuple:
    """What the ranking orders before `priority.level` (`specs/service.py` `rank_key`): a move only
    holds among specs that share it."""
    tier = row.get("tier", 2)
    wsjf = (row.get("service") or {}).get("wsjf")
    return (tier, (row.get("due") or "9999-12-31") if tier in (0, 1) else "",
            0 if wsjf is not None else 1, -(wsjf or 0))


def _numbers(low: tuple | None, high: tuple | None, count: int) -> list[int] | None:
    """`count` rising whole levels strictly between the keys `low` and `high` (None at an end of the
    group), or None when there is no room for them."""
    floor = None if low is None else low[0]
    ceiling = math.inf if high is None else high[0]
    if floor == math.inf:
        return None   # nothing sorts after a spec with no level, unless that one gets a level too
    if ceiling == math.inf:
        start = math.floor(floor) if floor is not None else 0
        return [start + GAP * n for n in range(1, count + 1)]
    top = math.ceil(ceiling)
    if floor is None:
        return [top - GAP * n for n in range(count, 0, -1)]
    start = math.floor(floor)
    if top - start - 1 < count:
        return None
    step = min(GAP, (top - start) // (count + 1))
    return [start + step * n for n in range(1, count + 1)]


def _relevel(keys: list[tuple], moved: int) -> dict[int, int]:
    """`{position: new level}` for the fewest neighbours of `moved` that must be written so the
    `(level, date, id)` keys, given in the wanted order, rise; empty when they already do."""
    if all(a < b for a, b in zip(keys, keys[1:])):
        return {}
    total = len(keys)
    # A level goes under zero only to put a spec above the whole group: that writes one spec.
    bottom = None if moved == 0 else (0,)
    for size in range(1, total + 1):
        for first in range(min(moved, total - size), max(0, moved - size + 1) - 1, -1):
            end = first + size
            if not all(a < b for part in (keys[:first], keys[end:]) for a, b in zip(part, part[1:])):
                continue
            levels = _numbers(keys[first - 1] if first else bottom, keys[end] if end < total else None, size)
            if levels is not None:
                return {first + n: level for n, level in enumerate(levels) if keys[first + n][0] != level}
    return {}


def _place(spec_id: str, level: object, composites: Mapping[str, list[dict]] | None) -> dict[str, Any]:
    """Where a spec sits: its level, the features and epics that list it and, for a story with no
    feature, the word for that: "Sem feature" under an epic, "Avulsa" under neither."""
    listed = (composites or {}).get(spec_id) or []
    features = [str(c["epic"]) for c in listed if c["level"] == "feature"]
    epics = [str(c["epic"]) for c in listed if c["level"] == "epic"]
    loose = None
    if composites is not None and level == "story" and not features:
        loose = "Sem feature" if epics else "Avulsa"
    return {"level": level, "features": features, "epics": epics, "loose": loose}


class Tarefas(Panel):
    """The project's specs: board, spec, epics, epic and decide over the `cq specs` verbs."""

    id = "tarefas"
    title = "Tarefas"
    section = "work"
    order = 20
    icon = "board"
    links = (Link("board", "Board", "board"),)
    screen = True
    source = "o store de specs deste projeto"
    cli = f"{CQ} rank --json"

    def __init__(self, loan=None) -> None:
        """Use `loan` (tests), or borrow `portal.store` on first use."""
        self._loan = loan
        self._closed: dict[tuple[str, str], dict] = {}   # an archived spec no longer changes

    # ── plumbing ─────────────────────────────────────────────────────────────────────────
    def loan(self):
        if self._loan is None:
            self._loan = borrow(STORE)
        return self._loan

    def available(self, ctx: PortalContext) -> str | None:  # noqa: ARG002
        if self.loan() is None or not hasattr(self.loan(), "verb"):
            return "o módulo quenching-specs não está ligado aqui: não há store para ler"
        return None

    def _verb(self, ctx: PortalContext, *argv: str, stdin: str | None = None) -> dict:
        code, payload = self.loan().verb(ctx.root, list(argv), stdin)
        if code != 0 or payload.get("ok") is False:
            self._refuse(payload)
        return payload

    @staticmethod
    def _refuse(payload: Mapping[str, Any]):
        code = str(payload.get("code") or "sp-portal-verb")
        message = str(payload.get("message") or payload.get("error") or code)
        if any(m in code for m in CONFLICT_MARKERS):
            raise Refused(409, code, f"o store mudou depois da leitura ({message}); recarregue e tente de novo")
        if "unknown" in code or "not-found" in code or code.endswith("-no-spec"):
            raise Refused(404, code, message)
        if "read-only" in code or "role" in code:
            raise Refused(403, code, message)
        raise Refused(422, code, message)

    @staticmethod
    def _rights(ctx: PortalContext) -> dict[str, Any]:
        writable = not ctx.read_only
        return {"writable": writable, "can_approve": writable,
                "store": "store só leitura" if ctx.read_only else "store de specs"}

    def _ranked(self, ctx: PortalContext) -> list[dict]:
        return list(self._verb(ctx, "rank")["specs"])

    def _open(self, ctx: PortalContext) -> list[dict]:
        """Every open spec: the full list's row, with the ranking's rank and priority. A spec with a
        blocked task (`- [!]`) or a task line the grammar does not read (`malformedTasks`, spec 2563)
        stands in the `blocked` column, as the verbs derive no such stage."""
        ranks = {str(r["id"]): r for r in self._ranked(ctx)}
        rows = []
        for row in self._verb(ctx, "list", "--full")["specs"]:
            if row.get("phase", "plans") != "plans":
                continue
            ranked = ranks.get(str(row["id"]), {})
            malformed = _malformed(row.get("malformedTasks"))
            stuck = int((row.get("tasks") or {}).get("blocked") or 0) > 0 or bool(malformed)
            derived = row.get("stage") or ranked.get("stage")
            stage = "blocked" if stuck else derived
            records = marked(row.get("records"))
            rows.append({**row, "id": str(row["id"]), "stage": stage, "malformed": malformed,
                         "rank": ranked.get("rank"), "priority": ranked.get("priority"),
                         "is_epic": row.get("level") == "epic",
                         "records": records, "lane": lane(derived, records)})
        return rows

    def _waiting(self, ctx: PortalContext, rows: list[dict] | None = None) -> list[dict]:
        found = []
        for s in self._open(ctx) if rows is None else rows:
            if s["stage"] == "ready" and "approved" not in s["records"] and not s["is_epic"]:
                found.append({"spec": s["id"], "title": s["title"], "kind": "approval", "since": str(s.get("date") or ""),
                              "reason": "pronta e sem aprovação"})
            elif s["stage"] == "blocked":
                found.append({"spec": s["id"], "title": s["title"], "kind": "decision", "since": str(s.get("date") or ""),
                              "reason": (f"linha {s['malformed'][0]['line']} não é lida como tarefa: "
                                         f"{s['malformed'][0]['text']}") if s["malformed"]
                              else "bloqueada, espera uma decisão"})
        return found

    def _composites(self, ctx: PortalContext) -> dict[str, list[dict]] | None:
        """Member id -> the composites that list it, each with its level (`schedule --all`). `None`
        when the store answers no index: no card then claims to be without a feature or an epic.
        A dependency cycle still answers the index, under exit 1."""
        _code, payload = self.loan().verb(ctx.root, ["schedule", "--all"], None)
        return payload.get("composites")

    def _subjects(self, ctx: PortalContext) -> tuple[list[dict[str, str]], str]:
        """The subjects the store declares, as `{id, name}`, and the one a capture takes by default."""
        config = self._verb(ctx, "config")
        declared = config.get("subjects") or {}
        default = (config.get("azurePlacement") or {}).get("defaultSubject")
        return ([{"id": key, "name": str(value.get("name") or key)} for key, value in declared.items()],
                default if default in declared else "")

    # ── summary and inbox ────────────────────────────────────────────────────────────────
    def summary(self, ctx: PortalContext) -> Summary:
        rows = self._open(ctx)
        waiting = self._waiting(ctx, rows)
        specs = [s for s in rows if not s["is_epic"]]
        return Summary("attention" if waiting else "ok", len(waiting),
                       f"{len(specs)} abertas · {len(waiting)} esperando decisão", self.source,
                       metrics=self._metrics(ctx, specs, waiting))

    def _metrics(self, ctx: PortalContext, specs: list[dict], waiting: list[dict]) -> tuple[Metric, ...]:
        """The home screen's numbers of this front."""
        lanes = {name: sum(1 for s in specs if s["lane"] == name) for name, _ in LANES}
        blocked = sum(1 for s in specs if s["stage"] == "blocked")
        mine = [w for w in waiting if w["spec"] in {s["id"] for s in specs}]
        found = [
            Metric("Specs", str(len(mine)), "decisão sua" if len(mine) == 1 else "decisões suas",
                   f"{lanes['build']} em execução · {blocked} {'bloqueada' if blocked == 1 else 'bloqueadas'}", f"{CQ} rank", "#/tarefas/board",
                   waits=bool(mine)),
            Metric("Specs abertas", str(len(specs)), "",
                   f"{lanes['triage']} em triagem · {lanes['design']} em desenho · {lanes['review']} em revisão",
                   f"{CQ} list", "#/tarefas/board",
                   (("running", lanes["build"] + lanes["review"]), ("design", lanes["triage"] + lanes["design"]))),
        ]
        closed = self._archived_since(ctx, DONE_DAYS)
        if closed is not None:
            found.append(Metric("Concluídas", str(closed["count"]), "", f"nos últimos {DONE_DAYS} dias",
                                f"{CQ} activity"))
        return tuple(found)

    def _archived_since(self, ctx: PortalContext, days: int) -> dict[str, Any] | None:
        """`{count, events}` of the specs archived in the last `days`, newest first; None on a store that keeps no
        activity feed."""
        since = (date.fromisoformat(today()) - timedelta(days=days)).isoformat()
        try:
            feed = self._verb(ctx, "activity", "--kind", "archive", "--since", since, "--limit", str(MAX_DONE))
        except Refused:
            return None
        return {"count": int(feed.get("count") or 0) + int(feed.get("omitted") or 0),
                "events": list(reversed(feed.get("events") or ()))}

    def _title(self, ctx: PortalContext, spec_id: str, rows: Mapping[str, dict]) -> str:
        return str(rows[spec_id]["title"] if spec_id in rows else self._archived(ctx, spec_id).get("title") or "")

    def _archived(self, ctx: PortalContext, spec_id: str) -> dict:
        """The `status` of a closed spec, read once: the archive does not change."""
        key = (ctx.root, spec_id)
        if key not in self._closed:
            try:
                status = self._verb(ctx, "status", spec_id)
            except Refused:
                return {}
            if status.get("phase") != "archive":
                return status
            self._closed[key] = status
        return self._closed[key]

    def today(self, ctx: PortalContext) -> list[Event]:
        """What the store recorded today, one line per spec and kind, newest first."""
        try:
            feed = self._verb(ctx, "activity", "--since", today(), "--limit", "200")
        except Refused:
            return []
        rows = {r["id"]: r for r in self._open(ctx)}
        found, seen = [], set()
        for event in reversed(feed.get("events") or ()):
            kinds = [event.get("kind"), *(event.get("fields") or ())]
            kind = next((k for k in kinds if k in _EVENTS), None)
            spec_id = str(event.get("spec") or "")
            if kind is None or not spec_id or (kind, spec_id) in seen:
                continue
            seen.add((kind, spec_id))
            title, state = _EVENTS[kind]
            actor = f" · {event['actor']}" if event.get("actor") else ""
            found.append(Event(str(event.get("at") or ""), title,
                               f"#{spec_id} {self._title(ctx, spec_id, rows)}{actor}", f"#/tarefas/spec:{spec_id}",
                               state))
            if len(found) == MAX_TODAY:
                break
        return found

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        return [
            InboxItem(self.id, f"{w['kind']}-{w['spec']}", w["title"], text=f"#{w['spec']} · {w['reason']}",
                      href=f"#/tarefas/spec:{w['spec']}", since=w["since"], kind=w["kind"],
                      action={"label": "Aprovar", "write": "approve", "body": {"spec": w["spec"]}}
                      if w["kind"] == "approval" else {})
            for w in self._waiting(ctx)
        ]

    # ── reads ────────────────────────────────────────────────────────────────────────────
    def reads(self):
        return {"board": self.board, "spec": self.spec, "epics": self.epics, "epic": self.epic,
                "decide": self.decide}

    def board(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """The open specs as stage columns and as steps, in rank order, filtered by `epic`, `tag`, `team`, `person` and
        `q`; the Concluída step holds what the store archived in the last `DONE_DAYS` days."""
        everything = self._open(ctx)
        comps = compositions(partial(self._verb, ctx), everything)
        epics = membership(comps, everything)
        specs = [s for s in everything if not s["is_epic"]]
        epic, tag, text = query.get("epic", ""), query.get("tag", ""), query.get("q", "").strip().lower()
        waiting_on: dict[str, list[str]] = {}
        composites = self._composites(ctx)
        if epic:
            items = self._composition(ctx, _spec_ref(epic, "epic"))["items"]
            waiting_on = {str(i["spec"]): [str(a) for a in i.get("waitingOn") or ()] for i in items if i.get("spec")}
            # The epic's own members, and the stories of the features among them.
            inside = set(waiting_on) | {member for member, listed in (composites or {}).items()
                                        if any(c["epic"] in waiting_on and c["level"] == "feature" for c in listed)}
            specs = [s for s in specs if s["id"] in inside]
        if tag:
            specs = [s for s in specs if tag in _tags(s)]
        team, person = query.get("team", ""), query.get("person", "")
        teams = sorted({str(s["team"]) for s in specs if s.get("team")})
        people = sorted({p for s in specs if (p := person_of(s))})
        if team:
            specs = [s for s in specs if s.get("team") == team]
        if person:
            specs = [s for s in specs if person_of(s) == person]
        if text:
            specs = [s for s in specs if text in s["title"].lower() or text in (s["id"], f"#{s['id']}")]
        stages = list(STAGES) + sorted({s["stage"] or "unknown" for s in specs} - set(STAGES))
        ordered = sorted(specs, key=lambda s: (s["rank"] is None, s["rank"] or 0, s["id"]))
        waits = {w["spec"] for w in self._waiting(ctx, everything)}
        cards = [self._card(s, waiting_on, epics, waits, composites) for s in ordered]
        columns = [{"stage": stage, "cards": [c for c in cards if c["stage"] == stage]} for stage in stages]
        lanes = [{"lane": name, "title": title, "cards": [c["id"] for c in cards if c["lane"] == name]}
                 for name, title in LANES if name != "done"]
        filtered = bool(epic or tag or team or person or text)
        closed = None if filtered else self._archived_since(ctx, DONE_DAYS)
        done = [self._done_card(ctx, e, epics, composites) for e in (closed or {}).get("events") or ()]
        if closed is not None:
            lanes.append({"lane": "done", "title": dict(LANES)["done"], "cards": [], "count": closed["count"],
                          "days": DONE_DAYS})
        subjects, default_subject = self._subjects(ctx)
        return {
            "subjects": subjects, "default_subject": default_subject,
            "columns": columns, "lanes": lanes, "done": [d for d in done if d],
            "teams": teams, "people": people,
            "total": len([s for s in everything if not s["is_epic"]]),
            "shown": len(specs),
            "epics": [{"id": s["id"], "title": s["title"]} for s in everything if s["is_epic"]],
            "tags": sorted({t for s in everything for t in _tags(s)}),
            "filters": {"epic": epic, "tag": tag, "team": team, "person": person, "q": query.get("q", "")},
            "version": _version(everything),
            "cli": f"{CQ} rank --json",
            **self._rights(ctx),
        }

    @staticmethod
    def _card(spec: dict, waiting_on: Mapping[str, list[str]], epics: Mapping[str, dict],
              waits: set[str], composites: Mapping[str, list[dict]] | None) -> dict[str, Any]:
        after = list(waiting_on.get(spec["id"], ()))
        return {
            "id": spec["id"], "title": spec["title"], "stage": spec["stage"] or "unknown", "rank": spec["rank"],
            "complexity": _complexity(spec), "lane": spec["lane"],
            **_place(spec["id"], spec.get("level"), composites),
            "epic": epics.get(spec["id"]), "tasks": progress(spec.get("tasks")),
            "team": spec.get("team") or None, "age_days": age_days(spec.get("date")),
            "waits": spec["id"] in waits, "due": spec.get("due") or None,
            "assignee": person_of(spec), "tags": _tags(spec),
            "claimed": _claimed(spec.get("claim")),
            "blocked": spec["stage"] == "blocked" or bool(after), "waiting_on": after,
            "approved": "approved" in spec["records"], "malformed": spec.get("malformed") or [],
        }

    def _done_card(self, ctx: PortalContext, event: Mapping[str, Any], epics: Mapping[str, dict],
                   composites: Mapping[str, list[dict]] | None) -> dict | None:
        """The card of a closed spec, or None when it was abandoned or cannot be read."""
        spec_id = str(event.get("spec") or "")
        status = self._archived(ctx, spec_id)
        outcome = (status.get("records") or {}).get("outcome")
        if status.get("phase") != "archive" or outcome not in (None, "done"):
            return None
        return {"id": spec_id, "title": str(status.get("title") or ""), "lane": "done",
                **_place(spec_id, status.get("level"), composites),
                "epic": epics.get(spec_id), "tasks": progress(status.get("tasks")), "tags": _tags(status),
                "team": status.get("team") or None, "assignee": person_of(status),
                "age_days": age_days(event.get("at"))}

    def spec(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """One spec: sections with their markdown, tasks, discoveries, decisions, records and links."""
        spec_id = _spec_ref(query.get("id"))
        status = self._verb(ctx, "status", spec_id)
        states = {s["heading"]: s["state"] for s in status.get("sections") or ()}
        filled = [h for h, state in states.items() if state == "filled"]
        bodies = {}
        if filled:
            shown = self._verb(ctx, "section", spec_id, ",".join(filled))
            bodies = {s["heading"]: str(s.get("body") or "").strip() for s in shown.get("sections") or ()}
        tasks = self._verb(ctx, "show", spec_id).get("tasks") or ()
        order = [h for h in SECTIONS if h in states or h in bodies]
        order += [h for h in [*states, *bodies] if h not in order]
        found = bodies.get("Discoveries", "")
        records = {k: v for k, v in (status.get("records") or {}).items() if v}
        branch, pr = _record(records, "branch"), _record(records, "pr")
        ready = status.get("ready") or {}
        rows = self._open(ctx)
        ranks = [r["id"] for r in sorted(rows, key=lambda r: (r["rank"] is None, r["rank"] or 0))]
        epics = membership(compositions(partial(self._verb, ctx), rows), rows)
        waiting = next((w for w in self._waiting(ctx, rows) if w["spec"] == str(status["id"])), None)
        return {
            "lane": lane(status.get("stage"), marked(records)), "trail": self._trail(status, records),
            "epic": epics.get(str(status["id"])), "created": str(status.get("date") or ""),
            "age_days": age_days(status.get("date")), "team": status.get("team") or None,
            "due": (status.get("service") or {}).get("due") or None,
            "rank": ranks.index(str(status["id"])) + 1 if str(status["id"]) in ranks else None, "open": len(ranks),
            "waiting": waiting, **self._links(ctx, str(status["id"]), rows),
            "id": str(status["id"]), "title": status.get("title", ""), "stage": status.get("stage"),
            "phase": status.get("phase", "plans"), "complexity": _complexity(records),
            "assignee": person_of(status), "claimed": _claimed(status.get("claim")),
            **_place(str(status["id"]), status.get("level"), self._composites(ctx)),
            "tags": _tags(status), "ready": bool(ready.get("ok")), "missing": list(ready.get("missing") or ()),
            "approved": bool(records.get("approved")),
            "sections": [{"heading": h, "state": states.get(h, "filled"), "body": bodies.get(h, "")}
                         for h in dict.fromkeys(order) if h != "Discoveries"],
            "tasks": [{"checked": str(t.get("state", " ")).strip().lower() == "x", "text": str(t.get("text", "")),
                       **({"blocked": True} if str(t.get("state", "")).strip() == "!" else {})} for t in tasks],
            "discoveries": [d for d in _bullets(found) if not d.startswith("decision:")],
            "decisions": [d.removeprefix("decision:").strip() for d in _bullets(found) if d.startswith("decision:")],
            "records": records,
            "links": {"branch": str(branch.get("work") or ""), "base": str(branch.get("base") or ""),
                      "pr": _http(pr.get("url")), "pr_number": str(pr.get("number") or "")},
            "cli": f"{CQ} show {status['id']} --json",
            **({"malformedTasks": lines} if (lines := _malformed((status.get("promote") or {}).get("malformedTasks")))
               else {}),
            **self._rights(ctx),
        }

    @staticmethod
    def _trail(status: Mapping[str, Any], records: Mapping[str, Any]) -> list[dict[str, str]]:
        """The steps of one spec, each `done`, `current` or `todo`, with the date its record carries or, on the build,
        the tasks done; an empty note is a date the store does not hold."""
        at = lane(status.get("stage"), marked(records))
        order = [name for name, _ in LANES]
        tasks = progress(status.get("tasks"))

        def day(*names: str) -> str:
            return next((str(d) for n in names if (d := _record(records, n).get("date"))), "")

        notes = {"triage": day("priority"), "design": day("approved", "refined"),
                 "build": f"{tasks['done']} de {tasks['total']} tasks" if tasks["total"] else "",
                 "review": day("reviewed", "pr"), "done": day("run", "swept") if at == "done" else ""}
        found = [{"step": "capture", "title": "Captura", "state": "done", "note": str(status.get("date") or "")}]
        for name, title in LANES:
            here = order.index(name) - order.index(at)
            state = "done" if here < 0 or at == "done" else "current" if here == 0 else "todo"
            found.append({"step": name, "title": title, "state": state, "note": notes[name] if here <= 0 else ""})
        return found

    def _links(self, ctx: PortalContext, spec_id: str, rows: list[dict]) -> dict[str, list[dict]]:
        """What `spec_id` depends on and what waits for it, from the schedule's own edges."""
        try:
            nodes = {str(n["id"]): n for n in self._verb(ctx, "schedule", "--all").get("nodes") or ()}
        except Refused:
            return {"depends_on": [], "dependents": []}
        steps = {r["id"]: "blocked" if r["stage"] == "blocked" else r["lane"] for r in rows}

        def row(other: str) -> dict[str, str]:
            node = nodes.get(other) or {}
            return {"id": other, "title": str(node.get("title") or ""),
                    "lane": steps.get(other) or ("done" if node.get("phase") == "archive" else "")}

        return {"depends_on": [row(str(d)) for d in (nodes.get(spec_id) or {}).get("dependsOn") or ()],
                "dependents": [row(i) for i, n in nodes.items() if spec_id in map(str, n.get("dependsOn") or ())]}

    def epics(self, ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
        """The open declared epics."""
        return {"epics": [{"id": s["id"], "title": s["title"], "stage": s["stage"], "phase": s.get("phase", "plans")}
                          for s in self._open(ctx) if s["is_epic"]],
                "cli": f"{CQ} list --json"}

    def _composition(self, ctx: PortalContext, epic_id: str) -> dict:
        status = self._verb(ctx, "status", epic_id)
        comp = status.get("composition")
        if not comp:
            lines = _malformed((status.get("promote") or {}).get("malformedTasks"))
            raise Refused(422, "sp-portal-not-epic", f"a spec {epic_id} não lista membros"
                          + (f"; linha {lines[0]['line']} não é lida como tarefa: {lines[0]['text']}" if lines else ""),
                          {"malformedTasks": lines} if lines else None)
        return {**comp, "status": status}

    def epic(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """One epic: waves, members with stage and progress, `after` edges and the critical path."""
        comp = self._composition(ctx, _spec_ref(query.get("id")))
        status = comp["status"]
        members = [
            {"label": str(i["label"]), "title": str(i.get("title", "")),
             "spec": None if i.get("spec") is None else str(i["spec"]), "group": i.get("group"),
             "status": i.get("status"), "stage": i.get("stage"), "after": [str(a) for a in i.get("after") or ()],
             "waiting_on": [str(a) for a in i.get("waitingOn") or ()],
             "blocked": i.get("stage") == "blocked" or bool(i.get("waitingOn")), "done": i.get("status") == "done"}
            for i in comp.get("items") or ()
        ]
        rows = {r["id"]: r for r in self._open(ctx)}
        waits = [w for w in self._waiting(ctx, list(rows.values())) if w["spec"] in {m["spec"] for m in members}]
        for m in members:
            row = rows.get(m["spec"]) or {}
            m.update(lane="done" if m["done"] else "blocked" if row.get("stage") == "blocked" else row.get("lane", ""),
                     tasks=progress(row["tasks"]) if row.get("tasks") else None, team=row.get("team") or None,
                     assignee=person_of(row), age_days=age_days(row["date"]) if row.get("date") else None,
                     due=row.get("due") or None)
        epic_id = str(status["id"])
        ranked = sorted((r for r in rows.values() if r["is_epic"]), key=lambda r: (r["rank"] is None, r["rank"] or 0))
        order = [r["id"] for r in ranked]
        texts = self._texts(ctx, status)
        counts = comp.get("progress") or {}
        return {
            "position": order.index(epic_id) + 1 if epic_id in order else None,
            "created": str(status.get("date") or ""), "tags": _tags(status), "team": status.get("team") or None,
            "assignee": person_of(status), "due": (status.get("service") or {}).get("due") or None,
            "objective": texts.get("Proposal") or texts.get("Problem") or "", "done_when": texts.get("Validation", ""),
            "waiting": waits,
            "groups": [{"wave": int(g.get("group") or 0), "title": wave_title(g.get("title"), int(g.get("group") or 0))}
                       for g in comp.get("groups") or ()],
            "id": epic_id, "title": status.get("title", ""), "stage": status.get("stage"),
            "level": comp.get("level"),
            "waves": [str(g.get("title", "")) for g in comp.get("groups") or ()], "members": members,
            "edges": [{"from": a, "to": m["label"]} for m in members for a in m["after"]],
            "progress": {k: int(counts.get(k, 0)) for k in ("done", "total", "blocked", "ready")},
            "critical_path": [str(c) for c in comp.get("criticalPath") or ()],
            "malformedTasks": _malformed(comp.get("malformedTasks")),
            "cli": f"{CQ} status {status['id']} --json",
        }

    def _texts(self, ctx: PortalContext, status: Mapping[str, Any]) -> dict[str, str]:
        """The epic's own words the screen quotes: the sections it filled among the three it reads."""
        filled = [s["heading"] for s in status.get("sections") or ()
                  if s["state"] == "filled" and s["heading"] in ("Problem", "Proposal", "Validation")]
        if not filled:
            return {}
        shown = self._verb(ctx, "section", str(status["id"]), ",".join(filled))
        return {s["heading"]: str(s.get("body") or "").strip() for s in shown.get("sections") or ()}

    def decide(self, ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
        """What waits for a person, each with the actions it allows."""
        items = [{**w, "actions": ["approve", "note"] if w["kind"] == "approval" else ["note"]}
                 for w in self._waiting(ctx)]
        return {"items": items, "cli": f"{CQ} rank --json", **self._rights(ctx)}

    # ── writes ───────────────────────────────────────────────────────────────────────────
    def writes(self):
        """Each write names its action of the role policy (`specs/roles.py` `PORTAL_ACTIONS`)."""
        return {"rank": Action(self.rank, action="prioritize"),
                "capture": Action(self.capture, action="capture"),
                "note": Action(self.note, action="capture"),
                "approve": Action(self.approve, action="approve")}

    @staticmethod
    def _writable(ctx: PortalContext) -> None:
        if ctx.read_only:
            raise Refused(403, "sp-read-only", "as escritas estão desligadas neste portal")

    def rank(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Move `spec` before or after another, refusing with 409 when the board moved since `version`."""
        self._writable(ctx)
        spec_id = _spec_ref(body.get("spec"), "spec")
        before, after = body.get("before"), body.get("after")
        if (before is None) == (after is None):
            raise Refused(422, "sp-portal-bad-input", "dê exatamente um de `before` ou `after`")
        anchor = _spec_ref(before if before is not None else after, "before" if before is not None else "after")
        if _version(self._open(ctx)) != body.get("version"):
            raise Refused(409, "sp-portal-board-changed",
                          "o board mudou desde que você o carregou; ele foi recarregado, tente o movimento de novo")
        ranked = sorted(self._ranked(ctx), key=lambda r: r["rank"])
        order = [str(r["id"]) for r in ranked]
        if spec_id not in order or anchor not in order:
            raise Refused(404, "sp-unknown-id", f"{spec_id} ou {anchor} não está no ranking")
        if spec_id == anchor:
            raise Refused(422, "sp-portal-bad-input", "uma spec não se ordena contra ela mesma")
        order.remove(spec_id)
        order.insert(order.index(anchor) + (0 if before is not None else 1), spec_id)
        rows = {str(r["id"]): r for r in ranked}
        groups = [_group(rows[i]) for i in order]
        if any(a > b for a, b in zip(groups, groups[1:])):
            raise Refused(422, "sp-portal-rank-group",
                          f"a #{spec_id} não pode ir para lá: a classe de serviço ou o WSJF ordenam antes do rank")
        dates = {s["id"]: str(s.get("date") or "") for s in self._open(ctx)}
        mates = [i for i, group in zip(order, groups) if group == _group(rows[spec_id])]
        keys = [(_level(rows[i].get("priority")), dates.get(i, ""), i) for i in mates]
        changed = []
        for position, level in _relevel(keys, mates.index(spec_id)).items():
            self._verb(ctx, "record", mates[position], "priority", f"--set=level={level}")
            changed.append(mates[position])
        return {"spec": spec_id, "order": order, "changed": changed}

    def capture(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Create a spec holding only its title and problem; the problem keeps its indentation (an
        indented first line is a code block), only the blank lines around it go. A `subject` must be
        one the store declares; without one the verb takes the declared default, or refuses."""
        self._writable(ctx)
        title = " ".join(_text(body, "title", MAX_TITLE).split())
        _text(body, "problem", MAX_TEXT)
        problem = str(body["problem"]).strip("\r\n").rstrip()
        flags = [f"--title={title}"]
        subject = str(body.get("subject") or "").strip()
        if subject:
            if subject not in {s["id"] for s in self._subjects(ctx)[0]}:
                raise Refused(422, "sp-portal-bad-input", f"o assunto `{subject}` não está declarado no store")
            flags.append(f"--subject={subject}")
        created = self._verb(ctx, "new", _slug(title), *flags)
        spec_id = str(created["id"])
        self._verb(ctx, "section", spec_id, "Problem", "--write", stdin=problem.rstrip() + "\n")
        return {"spec": spec_id}

    def note(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Append one discovery line to `spec`."""
        self._writable(ctx)
        spec_id = _spec_ref(body.get("spec"), "spec")
        text = " ".join(_text(body, "text", MAX_TEXT).split())
        self._verb(ctx, "discover", spec_id, "--", text)
        return {"spec": spec_id}

    def approve(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Stamp the human approval of `spec`; a spec that is not ready refuses."""
        self._writable(ctx)
        spec_id = _spec_ref(body.get("spec"), "spec")
        ready = self._verb(ctx, "status", spec_id).get("ready") or {}
        if not ready.get("ok"):
            raise Refused(422, "sp-portal-not-ready",
                          "a spec não está pronta; faltam: " + (", ".join(ready.get("missing") or ()) or "?"))
        self._verb(ctx, "record", spec_id, "approved", f"--set=date={today()}", "--set=by=human")
        return {"spec": spec_id}


PANEL = Tarefas()

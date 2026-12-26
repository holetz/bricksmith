"""The `portfolio` panel: the open epics with progress per wave, and the calendar of the work over its dates.

Ported from bricksmith (`src/bricksmith/portal/panels/portfolio.py`). Bricksmith read the store through a work source
that ran `cq specs ... --json` per request; here the reads are the same verbs (`list`, `status <epic>`, `schedule`)
run in this process through the `portal.store` loan, so a panel read answers what the verb answers. The panel writes only
the milestones and the links of the Marcos screen and of Fora de épico, each one verb (`marcos.py`), and invents nothing: a date is the schedule's own `start`, `target` or `end`, a spec with none of them is
listed apart and never placed on the calendar, and the critical path and the slip are the schedule's, not derived here. There is no tag filter: although `list --full`
and `status` carry a spec's tags, the panel does not offer one.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timezone
from typing import Any, Mapping

from quenching.common.lent import borrow
from quenching.portal.panel import Action, Link, Metric, Panel, PortalContext, Refused, Summary
from quenching.portal.panels import marcos, projetos, tarefas
from quenching.portal.panels.reading import (HEALTH, abandoned, health, lane, lines_unread, marked, membership, moved, partial, person_of, progress, spec_ref,
                                              wave_title)

STORE = "portal.store"
CQ = "cq specs"
ZOOMS = ("week", "month")
#: The history behind the indicators moves by the day: one reading serves this many seconds.
FLOW_SECONDS = 600.0
#: A refusal code naming a write that lost a race: the page reloads and asks again.
CONFLICT_MARKERS = tarefas.CONFLICT_MARKERS


def _day(value: object) -> str | None:
    """`value` when it is an ISO calendar date, else None (an unreadable date is no date)."""
    if not value:
        return None
    try:
        date.fromisoformat(str(value)[:10])
    except ValueError:
        return None
    return str(value)[:10]


def _span(node: Mapping[str, Any]) -> dict[str, Any] | None:
    """The bar of one schedule node from its own dates, or None when it has none."""
    start, target, end = _day(node.get("start")), _day(node.get("target")), _day(node.get("end"))
    first, last = start or target or end, end or target or start
    if first is None or last is None:
        return None
    first, last = min(first, last), max(first, last)
    return {"start": first, "end": last, "milestone": start is None and end is None}


def _blocked(member: Mapping[str, Any]) -> bool:
    return member["stage"] == "blocked" or bool(member["waiting_on"])


def _member(item: Mapping[str, Any]) -> dict[str, Any]:
    return {"label": str(item["label"]), "title": str(item.get("title", "")),
            "spec": None if item.get("spec") is None else str(item["spec"]), "group": item.get("group"),
            "status": item.get("status"), "stage": item.get("stage"),
            "waiting_on": [str(a) for a in item.get("waitingOn") or ()]}


def _state(member: Mapping[str, Any], rows: Mapping[str, dict]) -> str:
    """Where a member stands in the segmented bar: `done`, `blocked`, `build` (execution and review) or `design`
    (triage, design, and a member with no spec yet); `unread` when its store could not be read, which says nothing
    about it. A member that only waits for another is not blocked."""
    if member["status"] == "dropped":
        return "dropped"
    if member["status"] == "done":
        return "done"
    if member["status"] == "unreadable":
        return "unread"
    row = rows.get(member["spec"] or "", {})
    if member["status"] == "blocked" or member["stage"] == "blocked" or tarefas.blocked(row):
        return "blocked"
    return "build" if lane(member["stage"], marked(row.get("records"))) in ("build", "review") else "design"


def _count(states: list[str]) -> dict[str, int]:
    """The states by name; `unread` is there only when some store could not be read."""
    unread = states.count("unread")
    return {**{name: states.count(name) for name in ("done", "build", "design", "blocked")},
            **({"unread": unread} if unread else {})}


def _next_step(members: list[dict], rows: Mapping[str, dict]) -> dict[str, str]:
    """The one move the epic waits for, from its members in order: unblock, approve, finish what runs, take the next
    one that waits for nobody; with none of those, say which member's store was not read. An epic with every member
    done waits to be closed."""
    free = [m for m in members if not m["waiting_on"]]
    for verb, wanted in (("Destravar", lambda m: m["state"] == "blocked"),
                         ("Aprovar", lambda m: m["stage"] == "ready"),
                         ("Concluir", lambda m: m["state"] == "build"),
                         ("Definir", lambda m: m["state"] == "design")):
        found = next((m for m in free if m["state"] != "done" and wanted(m)), None)
        if found:
            return {"text": f"{verb} {found['title']}", "spec": found["spec"] or ""}
    unread = next((m for m in members if m["state"] == "unread"), None)
    if unread:
        return {"text": f"Sem leitura: {unread['title']}", "spec": ""}
    over = members and all(m["state"] in ("done", "dropped") for m in members)
    return {"text": "Concluir o épico" if over else "", "spec": ""}


def _units(members: list[dict]) -> dict[str, tuple[str, bool]]:
    """What the progress of `members` counts, `{key: (state, stuck)}`: each story once, a member that lists stories
    (`stories`, a feature) standing for them. A release is neither a story nor a feature and counts for nothing."""
    found: dict[str, tuple[str, bool]] = {}
    for m in members:
        if m.get("release"):
            continue
        below = m.get("stories")
        if below is not None:
            found.update(below)
        elif m["state"] != "dropped":
            found[m["spec"] or m["label"]] = (m["state"], m["state"] != "done" and _blocked(m))
    return found


def _waves(groups: list[str], members: list[dict]) -> list[dict[str, Any]]:
    """Done, blocked and total stories per wave, titled from the epic's groups without the number of their heading."""
    waves = []
    for group in sorted({m["group"] for m in members if m["group"] is not None}):
        units = _units([m for m in members if m["group"] == group]).values()
        states = [state for state, _ in units]
        waves.append({
            "wave": group, "title": wave_title(groups[group - 1] if 0 < group <= len(groups) else "", group),
            "segments": _count(states), "done": states.count("done"),
            "blocked": sum(1 for _, stuck in units if stuck), "total": len(states),
        })
    return waves


def _mix(members: list[dict]) -> dict[str, int]:
    mix: dict[str, int] = {}
    for m in members:
        key = m["stage"] or "unknown"
        mix[key] = mix.get(key, 0) + 1
    return mix


def _risk(members: list[dict], slips: Mapping[str, int]) -> list[dict[str, Any]]:
    """The open members that are blocked or slipping, each with the reason in words."""
    found = []
    for m in members:
        if m["status"] == "done" or m.get("state") == "dropped":
            continue
        reasons = []
        if _blocked(m):
            reasons.append(f"bloqueado por {', '.join(m['waiting_on'])}" if m["waiting_on"] else "bloqueado")
        if m["spec"] and m["spec"] in slips:
            reasons.append(f"atrasado {slips[m['spec']]} dias")
        if reasons:
            found.append({"label": m["label"], "title": m["title"], "spec": m["spec"], "reason": "; ".join(reasons)})
    return found


class Portfolio(Panel):
    """Epics as rows with wave progress, and the Gantt of the store's schedule."""

    id = "portfolio"
    title = "Portfólio"
    section = "work"
    order = 10
    icon = "portfolio"
    links = (Link("", "Portfólio", "portfolio"), Link("projeto", "Projeto", "panel"), Link("marcos", "Marcos", "marcos"),
             Link("gantt", "Gantt", "gantt"))
    screen = True
    source = "o store de specs deste projeto (cronograma e épicos, só leitura)"
    cli = f"{CQ} schedule --all --json"

    def __init__(self, loan=None) -> None:
        """Use `loan` (tests), or borrow `portal.store` on first use."""
        self._loan = loan
        self._history: dict[str, tuple[float, dict]] = {}

    # ── plumbing ─────────────────────────────────────────────────────────────────────────
    def loan(self):
        if self._loan is None:
            self._loan = borrow(STORE)
        return self._loan

    def available(self, ctx: PortalContext) -> str | None:  # noqa: ARG002
        if self.loan() is None or not hasattr(self.loan(), "verb"):
            return "o módulo quenching-specs não está ligado aqui: não há store para ler"
        return None

    def _verb(self, ctx: PortalContext, *argv: str) -> dict:
        code, payload = self.loan().verb(ctx.root, list(argv), None)
        if code != 0 or payload.get("ok") is False:
            name = str(payload.get("code") or "sp-portal-verb")
            message = str(payload.get("message") or payload.get("error") or name)
            # `sp-scope-conflict` and friends are bad requests, not a lost race.
            if any(m in name for m in CONFLICT_MARKERS) and name not in ("sp-scope-conflict", "sp-fields-conflict"):
                raise Refused(409, name, f"o store mudou depois da leitura ({message}); recarregue e tente de novo")
            raise Refused(422, name, message)
        return payload

    def _open_specs(self, ctx: PortalContext) -> dict[str, dict]:
        """`{id: row}` of every open spec, each with its `rank`, in the ranking's order."""
        ranks = {str(r["id"]): r["rank"] for r in self._verb(ctx, "rank")["specs"]}
        rows = [{**r, "id": str(r["id"]), "rank": ranks.get(str(r["id"]))}
                for r in self._verb(ctx, "list", "--full")["specs"] if r.get("phase", "plans") == "plans"]
        return {r["id"]: r for r in sorted(rows, key=lambda r: (r["rank"] is None, r["rank"] or 0))}

    @staticmethod
    def _epics_of(rows: Mapping[str, dict]) -> list[dict]:
        return [r for r in rows.values() if r.get("level") == "epic"]

    def _epic(self, ctx: PortalContext, epic_id: str) -> dict[str, Any]:
        status = self._verb(ctx, "status", epic_id)
        comp = status.get("composition")
        if not comp:
            raise Refused(422, "sp-portal-not-epic", f"a spec {epic_id} não lista membros")
        progress = comp.get("progress") or {}
        return {"groups": [str(g.get("title", "")) for g in comp.get("groups") or ()],
                "members": [_member(i) for i in comp.get("items") or ()],
                "under": [_member(i) for i in comp.get("under") or ()],
                "malformed": len(comp.get("malformedTasks") or ()),
                "progress": {k: int(progress.get(k, 0)) for k in ("done", "total", "blocked", "ready")}}

    def _schedule(self, ctx: PortalContext) -> dict:
        """`schedule --all`: the default selection keeps only the specs with an edge of their own, which would drop
        a spec that has a date and no dependency."""
        return self._verb(ctx, "schedule", "--all")

    @staticmethod
    def _slips(nodes: list[dict]) -> dict[str, int]:
        return {str(n["id"]): int(n.get("slipDays") or 0) for n in nodes if int(n.get("slipDays") or 0) > 0}

    @staticmethod
    def _spans(nodes: list[dict]) -> dict[str, dict]:
        return {str(n["id"]): span for n in nodes if (span := _span(n)) is not None}

    def _checking(self) -> int:
        """PRs the loan is still asking the provider about: their members read unverified meanwhile."""
        pending = getattr(self.loan(), "pending_lookups", None)
        return int(pending()) if pending else 0

    def _milestones(self, ctx: PortalContext) -> marcos.Milestones:
        return marcos.Milestones(self._verb, ctx, self._verb(ctx, "config"))

    def _row(self, ctx: PortalContext, summary: Mapping[str, Any], nodes: Mapping[str, dict], spans: Mapping[str, dict],
             slips: Mapping[str, int], specs: Mapping[str, dict], position: int,
             stories_of: Mapping[str, list[str]], releases: set[str], gone: set[str]) -> dict[str, Any]:
        epic_id, title = str(summary["id"]), str(summary.get("title", ""))
        tags = summary.get("tags") or []
        base = {"id": epic_id, "title": title, "position": position, "tags": [tags] if isinstance(tags, str) else tags,
                "team": summary.get("team") or None, "team_id": summary.get("team") or "",
                "person": person_of(summary)}
        try:
            epic = self._epic(ctx, epic_id)
        except Refused as error:  # one unreadable epic is its own row, never the page's failure
            return {**base, "error": error.message, "waves": [], "mix": {}, "at_risk": [], "dates": None,
                    "progress": None, "segments": _count([]), "health": "unread", "health_reason": error.message, "due": None,
                    "next": {"text": "", "spec": ""}, "members": []}
        judged = []
        members = [{**m, "state": "dropped" if m["spec"] in gone else "done" if m["spec"] and m["status"] == "dropped"
                    else _state(m, specs), "release": m["spec"] in releases}
                   for m in (*epic["members"], *epic["under"])]
        for m in members:
            under = stories_of.get(m["spec"] or "", ())
            states = {s: "dropped" if s in gone else "done" if s not in specs else _state(
                {"status": None, "stage": specs[s].get("stage"), "spec": s}, specs) for s in under}
            judged += [(m["spec"] or m["label"], m["state"]), *states.items()]
            m["stories"] = ({s: (state, state == "blocked") for s, state in states.items()
                             if s not in releases and s not in gone}
                            if under else None)
            m["carried"] = {s: state for s, state in states.items() if s in releases}
        # The releases the epic holds, its own and those of its features: no count takes them, the health does.
        carried = {s: state for m in members for s, state in m["carried"].items()}
        carried.update({m["spec"]: m["state"] for m in members if m["release"]})
        dated = [spans[m["spec"]] for m in members if m["spec"] and m["spec"] in spans]
        dates = {"start": min(s["start"] for s in dated), "end": max(s["end"] for s in dated)} if dated else None
        segments = _count([state for state, _ in _units(members).values()])
        targets = sorted(spans[m["spec"]]["end"] for m in members
                         if m["spec"] in spans and m["state"] not in ("done", "dropped"))
        due = _day(summary.get("due"))
        found = health(judged, nodes, due, [lines_unread(epic["malformed"])] if epic["malformed"] else [])
        return {**base, "segments": segments, "health": found["key"], "health_reason": found["reason"],
                "open_releases": sum(1 for state in carried.values() if state not in ("done", "dropped")), "due": due or (targets[0] if targets else None),
                "due_is": "epic" if due else "member", "next": _next_step(members, specs),
                "members": [{k: m[k] for k in ("title", "spec", "group", "state")} for m in members],
                "error": None, "waves": _waves(epic["groups"], members),
                "mix": _mix(members), "at_risk": _risk(members, slips), "dates": dates,
                "progress": epic["progress"]}

    # ── summary ──────────────────────────────────────────────────────────────────────────
    def summary(self, ctx: PortalContext) -> Summary:
        _, rows, _ = self._rows(ctx)
        checking = self._checking()
        risk = sum(len(r["at_risk"]) for r in rows)
        text = f"{len(rows)} épicos · {risk} membros em risco"
        if checking:
            text += f" · consultando {checking} PRs"
        return Summary("attention" if risk else "ok", risk, text, self.source, metrics=self._metrics(rows))

    @staticmethod
    def _metrics(rows: list[dict]) -> tuple[Metric, ...]:
        """The home screen's numbers of this front; none without an epic."""
        if not rows:
            return ()
        by_health = {name: sum(1 for r in rows if r["health"] == name) for name in HEALTH}
        unread = f" · {by_health['unread']} sem poder julgar" if by_health["unread"] else ""
        done = sum(r["segments"]["done"] for r in rows)
        total = sum(sum(r["segments"].values()) for r in rows)
        found = [Metric(f"Portfólio · {len(rows)} {'épico' if len(rows) == 1 else 'épicos'}", str(by_health["risk"]),
                        "em risco", f"{by_health['late']} em atraso · {by_health['on-time']} no prazo{unread}",
                        f"{CQ} schedule", "#/portfolio",
                        (("critical", by_health["late"]), ("attention", by_health["risk"]),
                         ("ok", by_health["on-time"]), ("unknown", by_health["undated"] + by_health["unread"])))]
        if total:
            found.append(Metric("Avanço dos épicos", f"{round(100 * done / total)}%", "",
                                f"{done} de {total} stories concluídas", f"{CQ} status", "#/portfolio",
                                (("running", done), ("unknown", total - done))))
        return tuple(found)

    # ── reads ────────────────────────────────────────────────────────────────────────────
    def reads(self):
        return {"portfolio": self.portfolio, "gantt": self.gantt, "marcos": self.marcos, "projeto": self.projeto,
                "effort-milestone": lambda ctx, query: marcos.effort_totals(self._verb, ctx, query.get("id")),
                "effort-project": lambda ctx, query: projetos.effort_totals(self._verb, ctx, query.get("id") or "")}

    def writes(self):
        return {"milestone-new": Action(self.milestone_new, action="prioritize"),
                "milestone-date": Action(self.milestone_date, action="prioritize"),
                "milestone-order": Action(self.milestone_order, action="prioritize"),
                "milestone-link": Action(self.milestone_link, action="plan"),
                "epic-link": Action(self.epic_link, action="plan"),
                "epic-new": Action(self.epic_new, action="capture"),
                "epic-team": Action(self.epic_team, action="scope"),
                "rank": Action(self.rank, action="prioritize")}

    def portfolio(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Every open epic as a row in the ranking's order, the indicators and the open specs outside every epic, with
        level, type and the milestones each serves."""
        specs, rows, gone = self._rows(ctx)
        config = self._verb(ctx, "config")
        labels = marcos.type_names(config)
        milestones = self._milestones(ctx)
        composites = self._schedule(ctx).get("composites") or {}
        members = {m["spec"] for r in rows for m in r["members"]}
        everything = self._everything(ctx)
        # The epics' own members, and the stories of the features among them.
        inside = members | {spec for spec, listed in composites.items()
                            if any(c["level"] == "feature" and str(c["epic"]) in members
                                   and not moved(spec, str(c["epic"]), composites, everything) for c in listed)}
        stories_of = self._stories_of(composites, everything)
        releases = self._releases(composites)
        for row in rows:
            listed = [m["spec"] for m in row["members"] if m["spec"]]
            own = [s for s in listed if s not in gone]
            below = [s for f in listed for s in stories_of.get(f, ()) if s not in gone]
            kinds = [specs[s].get("workItemType") for s in {*own, *below} - releases if s in specs]
            stories = {*below, *(s for s in own if (specs.get(s) or {}).get("level") != "feature")} - releases
            row["size"] = {"features": sum(1 for s in own if (specs.get(s) or {}).get("level") == "feature"),
                           "stories": len(stories), "releases": len(releases.intersection((*own, *below)))}
            row["types"] = [{"id": k, "name": marcos.type_label(labels, k), "count": kinds.count(k)}
                            for k in sorted({k for k in kinds if k})]
            row["next_milestone"] = milestones.next_of([row["id"], *own, *below])
            row["milestones"] = sorted({i for s in [row["id"], *own, *below] for i in milestones.by_spec.get(s, ())})
        # A story of a feature that is itself outside every epic is counted inside its feature.
        outside = [s for s in specs.values() if s.get("level") != "epic" and s["id"] not in inside]
        ids = {s["id"] for s in outside}
        shown = [s for s in outside
                 if not any(c["level"] == "feature" and str(c["epic"]) in ids for c in composites.get(s["id"], ()))]
        loose = []
        for s in shown:
            kind = s.get("workItemType")
            below = stories_of.get(s["id"], ())
            loose.append({
                "id": s["id"], "title": str(s.get("title") or ""), "level": s.get("level") or "story",
                "type": marcos.type_label(labels, kind), "type_id": kind,
                "lane": "blocked" if tarefas.blocked(s) else lane(s.get("stage"), marked(s.get("records"))),
                "tasks": progress(s.get("tasks")), "team": s.get("team") or None, "person": person_of(s),
                "due": _day(s.get("due")), "milestone": milestones.next_of([s["id"]]),
                "stories": len(set(below) - releases - gone) if s.get("level") == "feature" else None,
                "releases": len(releases.intersection(below)),
            })
        project = query.get("project", "")
        within = projetos.scope(self._verb, ctx, project)
        if within is not None:
            rows = [r for r in rows if r["id"] in within or any(m["spec"] in within for m in r["members"])]
            loose = [s for s in loose if s["id"] in within]
        people, teams = marcos.people_names(config), marcos.team_names(config)
        for item in (*rows, *loose):
            item["team"] = teams.get(item["team"], item["team"]) if item.get("team") else None
            item["person"] = people.get(item["person"], item["person"]) if item.get("person") else None
        board = tarefas.Tarefas(loan=self.loan())
        subjects, default_subject = board._subjects(ctx, config)
        return {"version": tarefas._version(board._open(ctx)), "subjects": subjects,
                "default_subject": default_subject,
                "teams": [{"id": k, "name": v} for k, v in teams.items()],
                "rows": rows, "loose": loose, "indicators": self._indicators(ctx, specs),
                "projects": projetos.listing(self._verb, ctx), "filters": {"project": project},
                "checking": self._checking(), "milestones": [milestones.chip(m["id"]) for m in milestones.list if not m["delivered"]],
                "epics": [{"id": r["id"], "title": r["title"]} for r in rows],
                "writable": not ctx.read_only, "cli": f"{CQ} status <épico> --json"}

    def marcos(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """The milestones by date, and the one asked for: its forecast, "pronto quando", what it shares and every
        story of its scope with why it is there."""
        config = self._verb(ctx, "config")
        labels, people = marcos.type_names(config), marcos.people_names(config)
        milestones = marcos.Milestones(self._verb, ctx, config)
        current = milestones.current(query.get("id", ""))
        cards = [{**marcos.card(m), "order": m["order"], "motive": m["motive"], "orderable": marcos.orderable(m),
                  "impediments": len(m["impediments"])} for m in sorted(milestones.list, key=marcos.queue_key)]
        base = {"milestones": cards, "selected": None, "writable": not ctx.read_only, "today": marcos.today(),
                "version": marcos.order_version(config.get("milestones") or []),
                "specs": [], "cli": f"{CQ} milestones --json"}
        specs = self._open_specs(ctx)
        base["specs"] = [{"id": s["id"], "title": str(s.get("title") or "")} for s in specs.values()]
        if current is None:
            return base
        everything = {str(r["id"]): r for r in self._verb(ctx, "list", "--full", "--phase", "all")["specs"]}
        composites = self._schedule(ctx).get("composites") or {}
        titles = {i: str(r.get("title") or "") for i, r in everything.items()}
        rows, epics = [], set()
        for spec, row in current["rows"].items():
            listed = composites.get(spec) or []
            epics |= {str(c["epic"]) for c in listed if c["level"] == "epic"}
            if not row.get("story"):
                continue
            features = [str(c["epic"]) for c in listed if c["level"] == "feature"]
            for feature in features:
                epics |= {str(c["epic"]) for c in composites.get(feature) or () if c["level"] == "epic"}
            own = [str(c["epic"]) for c in listed if c["level"] == "epic"] or \
                  [str(c["epic"]) for f in features for c in composites.get(f) or () if c["level"] == "epic"]
            full = everything.get(spec) or {}
            kind = full.get("workItemType")
            records = marked(full.get("records"))
            step = "done" if row.get("done") else "blocked" if row.get("blocked") else lane(row.get("stage"), records)
            waits = step != "blocked" and row.get("stage") == "ready" and "approved" not in records
            who = person_of(full)
            place = [f"Feature · {titles.get(features[0], '#' + features[0])}" if features else "Sem feature"]
            if own:
                place.append(titles.get(own[0], "#" + own[0]))
            rows.append({
                "id": spec, "title": str(row.get("title") or ""), "type": marcos.type_label(labels, kind),
                "type_id": kind, "place": " · ".join(place), "step": step, "waits": waits,
                "tasks": {"done": row["tasks"]["checked"], "total": row["tasks"]["total"]},
                "who": people.get(who, who) if who else None, "why": marcos.why(row), "done": bool(row.get("done")),
                "stage": row.get("stage"), "blocked": bool(row.get("blocked")),
                "also": [milestones.chip(i) for i in row.get("otherMilestones") or () if i in milestones.index],
            })
        order = {"blocked": 0, "build": 2, "review": 2, "design": 3, "triage": 4, "done": 5}
        rows.sort(key=lambda r: (order.get(r["step"], 3) if not r["waits"] else 1, r["id"]))
        base["selected"] = {
            **marcos.card(current), "owner": current["owner"], "forecast": current["forecast"],
            "done_when": current["done_when"], "epics": len(epics), "rows": rows,
            "motive": current["motive"], "text": current["text"],
            "history": marcos.history(current, people), "impediments": marcos.impediments(current),
            "shared": marcos.shared(milestones, current["id"]),
            "waiting": sum(1 for r in rows if r["waits"]), "command": marcos.ready_command(rows),
        }
        return base

    def projeto(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Every project and the one asked for, else the first active: progress, milestones with what is missing, the
        stories in no milestone and its epics. Dates are the schedule's."""
        listed = projetos.listing(self._verb, ctx)
        wanted = query.get("id") or next((p["id"] for p in listed if p["state"] == "active"),
                                         listed[0]["id"] if listed else "")
        selected = None
        if wanted:
            spans = self._spans(list(self._schedule(ctx).get("nodes") or ()))
            selected = projetos.view(self._verb, ctx, wanted, self._everything(ctx), spans)
        return {"projects": listed, "selected": selected, "today": marcos.today(),
                "cli": selected["cli"] if selected else f"{CQ} projects --json"}

    def milestone_new(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        self._writable(ctx)
        return marcos.create(self._verb, ctx, body)

    def milestone_date(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        self._writable(ctx)
        return marcos.move(self._verb, ctx, body)

    def milestone_order(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        self._writable(ctx)
        return marcos.reorder(self._verb, ctx, body)

    def milestone_link(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        self._writable(ctx)
        ident = marcos.milestone_id(body.get("milestone"))
        spec = spec_ref(body.get("spec"), "spec")
        self._verb(ctx, "milestone", spec, "--add", ident)
        return {"spec": spec, "milestone": ident}

    def epic_link(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        self._writable(ctx)
        epic, spec = spec_ref(body.get("epic"), "epic"), spec_ref(body.get("spec"), "spec")
        self._verb(ctx, "link", "add", epic, spec)
        return {"spec": spec, "epic": epic}

    def epic_new(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """A new declared epic: the board's capture with `level: epic`."""
        self._writable(ctx)
        return tarefas.Tarefas(loan=self.loan()).capture(ctx, {**body, "level": "epic"})

    def epic_team(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Set the team of the selected epics, one `team` verb each, only over the team `shown` for each, the one
        the screen read."""
        self._writable(ctx)
        chosen = body.get("specs")
        if not isinstance(chosen, list) or not chosen or len(chosen) > 100:
            raise Refused(422, "sp-portal-bad-input", "`specs` é a lista dos épicos escolhidos")
        specs = [spec_ref(s, "specs") for s in chosen]
        team = str(body.get("team") or "")
        if team not in marcos.team_names(self._verb(ctx, "config")):
            raise Refused(422, "sp-portal-bad-input", "`team` não é um time do store")
        shown = body.get("shown")
        if shown is None:
            raise Refused(409, "sp-team-shown-missing", "esta tela não informa o time que mostrou, e nada foi "
                          "gravado: recarregue a página, confira e escolha de novo")
        if not isinstance(shown, dict) or not all(isinstance(shown.get(s), str) for s in specs):
            raise Refused(400, "sp-portal-bad-type", "`shown` é o time que a tela mostrava em cada épico")
        # Every choice is checked before the first write, over what the remote holds now.
        board = tarefas.Tarefas(loan=self.loan())
        board._fetch(ctx)
        epics = {e["id"]: e for e in self._epics_of(self._open_specs(ctx))}
        if missing := [s for s in specs if s not in epics]:
            raise Refused(422, "sp-portal-bad-input", f"não são épicos abertos: {', '.join('#' + s for s in missing)}")
        if changed := [s for s in specs if str(epics[s].get("team") or "") != shown[s]]:
            raise self._team_moved(changed)
        for n, spec in enumerate(specs):
            try:
                code, payload = board._retried(ctx, ["team", spec, team, f"--expect={shown[spec]}"])
                if payload.get("code") == "sp-team-changed":
                    raise self._team_moved([spec])
                if code != 0 or payload.get("ok") is False:
                    board._refuse(payload)
            except Refused as error:
                if not n:
                    raise
                raise partial(error, f"o time de {', '.join('#' + s for s in specs[:n])}") from None
        return {"specs": specs, "team": team}

    @staticmethod
    def _team_moved(ids: list[str]) -> Refused:
        named = ", ".join(f"#{i}" for i in ids)
        return Refused(409, "sp-team-changed", f"o time de {named} mudou depois que esta tela o leu, e nada foi "
                       "gravado nele: confira a tabela recarregada e escolha de novo")

    def rank(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """A drag on the table is the board's rank move, with the same version check."""
        return tarefas.Tarefas(loan=self.loan()).rank(ctx, body)

    @staticmethod
    def _writable(ctx: PortalContext) -> None:
        if ctx.read_only:
            raise Refused(403, "sp-read-only", "as escritas estão desligadas neste portal")

    @staticmethod
    def _stories_of(composites: Mapping[str, list[dict]], rows: Mapping[str, dict]) -> dict[str, list[str]]:
        """`{feature id: its story ids}`; a story that moved out of an abandoned feature is not its own."""
        found: dict[str, list[str]] = {}
        for spec, listed in composites.items():
            for c in listed:
                if c["level"] == "feature" and not moved(spec, str(c["epic"]), composites, rows):
                    found.setdefault(str(c["epic"]), []).append(spec)
        return found

    @staticmethod
    def _releases(composites: Mapping[str, list[dict]]) -> set[str]:
        """The ids of the releases that list a member, open or archived."""
        return {str(c["epic"]) for listed in composites.values() for c in listed if c["level"] == "release"}

    def _everything(self, ctx: PortalContext) -> dict[str, dict]:
        """`{id: row}` of every spec, open and archived, as the store holds it now."""
        return {str(r["id"]): r for r in self._verb(ctx, "list", "--full", "--phase", "all")["specs"]}

    def _rows(self, ctx: PortalContext) -> tuple[dict[str, dict], list[dict], set[str]]:
        schedule = self._schedule(ctx)
        nodes = list(schedule.get("nodes") or ())
        spans, slips = self._spans(nodes), self._slips(nodes)
        specs = self._open_specs(ctx)
        releases = self._releases(schedule.get("composites") or {})
        everything = self._everything(ctx)
        gone = {i for i, r in everything.items() if abandoned(r)}
        stories_of = self._stories_of(schedule.get("composites") or {}, everything)
        return specs, [self._row(ctx, e, {str(n["id"]): n for n in nodes}, spans, slips, specs, n, stories_of, releases, gone)
                       for n, e in enumerate(self._epics_of(specs), 1)], gone

    def _flow(self, ctx: PortalContext) -> dict:
        """`cq specs flow`, one reading for `FLOW_SECONDS`: it walks the whole archive."""
        held = self._history.get(ctx.root)
        if held is None or time.monotonic() - held[0] > FLOW_SECONDS:
            try:
                held = (time.monotonic(), self._verb(ctx, "flow"))
            except Refused:
                return {}
            self._history[ctx.root] = held
        return held[1]

    def _indicators(self, ctx: PortalContext, specs: Mapping[str, dict]) -> list[dict[str, str]]:
        """The numbers over the table. One the store has too little history for is left out."""
        flow, found = self._flow(ctx), []
        weeks = (flow.get("throughput") or {}).get("perWeek") or []
        if (flow.get("throughput") or {}).get("status") == "ok" and len(weeks) >= 8:
            last, before = sum(weeks[-4:]), sum(weeks[-8:-4])
            found.append({"label": "Entregas em 4 semanas", "value": str(last),
                          "text": f"{last - before:+d} sobre as 4 anteriores"})
        lead = (flow.get("production") or {}).get("leadTime") or {}
        cycle = flow.get("sle") or {}
        if lead.get("status") == "ok":
            found.append({"label": "Lead time mediano", "value": f"{lead['percentiles']['50']} d",
                          "text": "captura até produção"})
        elif cycle.get("status") == "ok":
            found.append({"label": "Ciclo mediano", "value": f"{cycle['percentiles']['50']} d",
                          "text": "aprovação até concluída"})
        ready = sum(1 for s in specs.values() if s.get("stage") == "ready" and s.get("level") != "epic"
                    and "approved" not in marked(s.get("records")))
        found.append({"label": "Espera por decisão", "value": str(ready),
                      "text": "spec pronta sem aprovação" if ready == 1 else "specs prontas sem aprovação"})
        aging = flow.get("aging") or {}
        if cycle.get("status") == "ok":
            found.append({"label": "Acima do prazo habitual", "value": str(int(aging.get("overSle") or 0)),
                          "text": f"de {int(aging.get('count') or 0)} em andamento · habitual {cycle.get('sleDays')} d"})
        return found

    def gantt(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """The dated bars, the edges between them, the critical path and the specs without dates, narrowed by `epic`."""
        zoom = query.get("zoom", "week") or "week"
        if zoom not in ZOOMS:
            raise Refused(422, "sp-portal-bad-input", f"zoom deve ser {' ou '.join(ZOOMS)}")
        epic_id = query.get("epic", "").lstrip("#")
        schedule = self._schedule(ctx)
        nodes_all = [n for n in schedule.get("nodes") or () if n.get("kind") != "step"]
        path = [str(c) for c in schedule.get("criticalPath") or ()]
        members = {m["spec"] for m in self._epic(ctx, epic_id)["members"] if m["spec"]} if epic_id else None
        specs = self._open_specs(ctx)
        epics = [{"id": e["id"], "title": str(e.get("title", ""))} for e in self._epics_of(specs)]
        lists = {}
        for epic in epics:
            if epic_id in ("", epic["id"]):
                try:
                    lists[epic["id"]] = self._epic(ctx, epic["id"])
                except Refused:   # the portfolio shows why; here the epic only has no row
                    continue
        inside = membership({key: {"items": e["members"]} for key, e in lists.items()}, epics)
        states = {m["spec"]: _state(m, specs) for e in lists.values() for m in e["members"] if m["spec"]}
        everything = self._everything(ctx)
        gone = {i for i, r in everything.items() if abandoned(r)}
        project = query.get("project", "")
        within = projetos.scope(self._verb, ctx, project)
        if within is not None:
            # An abandoned feature is in no scope, and gantt.js needs it to place the stories it lists in their epic.
            composites = schedule.get("composites") or {}
            kept = within | {str(c["epic"]) for i in within for c in composites.get(i) or ()
                             if c["level"] == "feature" and str(c["epic"]) in gone
                             and not moved(str(i), str(c["epic"]), composites, everything)}
            nodes_all = [n for n in nodes_all if str(n["id"]) in kept]
        nodes = [n for n in nodes_all if members is None or str(n["id"]) in members]
        # A human step is no spec: it has its own rows, never a bar, a count or an undated entry.
        waits = {str(i) for n in nodes for i in n.get("afterSteps") or ()}
        if project:
            waits |= {f"step:{i}" for i in projetos.step_ids(self._verb, ctx, project)}
        step_nodes = [n for n in schedule.get("nodes") or () if n.get("kind") == "step"
                      and (members is None and within is None or str(n["id"]) in waits)]
        shown = {str(n["id"]) for n in nodes}
        bars, undated = [], []
        for node in nodes:
            span = _span(node)
            node_id = str(node["id"])
            if span is None:
                if node.get("phase", "plans") == "plans":
                    undated.append({"id": node_id, "title": str(node.get("title") or "")})
                continue
            bars.append({
                "id": node_id, "title": str(node.get("title") or ""), **span,
                "critical": node_id in path or bool(node.get("critical")), "slip_days": int(node.get("slipDays") or 0),
                "phase": str(node.get("phase") or "plans"), "epic": (inside.get(node_id) or {}).get("id"),
                "state": self._bar_state(node, states, specs, gone),
                "tasks": progress((specs.get(node_id) or {}).get("tasks")),
                "person": person_of(specs.get(node_id) or {}),
                "depends_on": [str(d) for d in node.get("dependsOn") or () if str(d) in shown],
                "waits_for": [str(d) for d in node.get("afterSteps") or ()],
            })
        bar_ids = {b["id"] for b in bars}
        reason = None
        if not nodes_all:
            reason = "o store não deriva cronograma"
        elif not bars:
            reason = "nenhuma spec desta vista tem data de início, meta ou fim"
        groups = []
        for position, epic in enumerate(epics, 1):
            own = [b for b in bars if b["epic"] == epic["id"]]
            if own:
                groups.append({**epic, "position": position, "start": min(b["start"] for b in own),
                               "end": max(b["end"] for b in own), "progress": lists[epic["id"]]["progress"]})
        milestones = self._milestones(ctx)
        config = self._verb(ctx, "config")
        items = self._items(ctx, specs, nodes_all, states, milestones, config, gone, everything)
        labels, team_of = marcos.type_names(config), marcos.team_names(config)
        used = {i["type_id"] for i in items.values() if i["type_id"]}
        listed = milestones.list
        if within is not None:
            listed = [m for m in listed if within.intersection(m["rows"])]
            epics = [e for e in epics if e["id"] in within or any(e["id"] in i["epics"] for i in items.values())]
        return {
            "projects": projetos.listing(self._verb, ctx),
            "groups": groups,
            "items": items,
            "milestones": [{**marcos.card(m), "stories": sorted(k for k, r in m["rows"].items() if r.get("story")),
                            "done": m["delivered"]} for m in listed],
            "teams": [{"id": k, "name": team_of.get(k, k)}
                      for k in sorted({str(s["team"]) for s in specs.values() if s.get("team")})],
            "types": [{"id": k, "name": marcos.type_label(labels, k)} for k in sorted((set(labels) | used) - {"epic"})],
            "bars": bars,
            "steps": [{**row, "critical": bool(node.get("critical")),
                       "specs": [str(n["id"]) for n in nodes if str(node["id"]) in (n.get("afterSteps") or ())]}
                      for node, row in zip(step_nodes, projetos.step_rows(
                          [n["step"] for n in step_nodes], marcos.people_names(config)))],
            "edges": [{"from": d, "to": b["id"]} for b in bars for d in b["depends_on"] if d in bar_ids],
            "critical_path": path, "undated": undated,
            "today": datetime.now(timezone.utc).date().isoformat(),
            "zoom": zoom, "epics": epics, "filters": {"epic": epic_id, "project": project}, "reason": reason,
            "cli": f"{CQ} schedule --all --json",
        }


    def _items(self, ctx: PortalContext, specs: Mapping[str, dict], nodes: list[dict], states: Mapping[str, str],
               milestones: marcos.Milestones, config: Mapping[str, Any], gone: set[str],
               rows: Mapping[str, dict]) -> dict[str, dict]:
        """Every spec a row of the Gantt can name, dated or not: what it is, who has it and where it sits."""
        labels, people, teams = (marcos.type_names(config), marcos.people_names(config),
                                 marcos.team_names(config))
        composites = self._schedule(ctx).get("composites") or {}
        dated = {str(n["id"]): (n, span) for n in nodes if (span := _span(n)) is not None}
        # A person's load is drawn once, under their own team in the directory.
        home = {str(p["id"]): teams.get(str(p["teams"][0]), p["teams"][0])
                for p in config.get("people") or () if p.get("teams")}
        found = {}
        for node in nodes:
            spec = str(node["id"])
            row = rows.get(spec) or {}
            listed = composites.get(spec) or []
            kind, who = row.get("workItemType"), person_of(row)
            span = dated.get(spec, (None, None))[1]
            found[spec] = {
                "id": spec, "title": str(row.get("title") or node.get("title") or ""),
                "level": row.get("level") or "story", "type": marcos.type_label(labels, kind),
                "type_id": kind, "team": teams.get(str(row.get("team")), row.get("team")) if row.get("team") else None,
                "team_id": row.get("team") or None, "person": people.get(who, who) if who else None,
                "person_team": home.get(str(who)),
                "state": self._bar_state(node, states, specs, gone), "tasks": progress(row.get("tasks")),
                "features": [str(c["epic"]) for c in listed
                             if c["level"] == "feature" and not moved(spec, str(c["epic"]), composites, rows)],
                "epics": [str(c["epic"]) for c in listed if c["level"] == "epic"],
                "start": span["start"] if span else None, "end": span["end"] if span else None,
            }
        return found

    @staticmethod
    def _bar_state(node: Mapping[str, Any], states: Mapping[str, str], specs: Mapping[str, dict],
                   gone: set[str]) -> str:
        """The bar's color: the member's state in its epic, else the spec's own step; a closed spec is `done`."""
        node_id = str(node["id"])
        if node_id in gone:
            return "dropped"
        if node.get("phase") == "archive":
            return "done"
        if node_id in states:
            return states[node_id]
        row = specs.get(node_id) or {}
        return _state({"status": None, "stage": row.get("stage"), "spec": node_id}, specs)


PANEL = Portfolio()

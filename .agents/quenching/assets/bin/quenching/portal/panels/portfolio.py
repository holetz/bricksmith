"""The `portfolio` panel: the open epics with progress per wave, and the calendar of the work over its dates.

Ported from bricksmith (`src/bricksmith/portal/panels/portfolio.py`). Bricksmith read the store through a work source
that ran `cq specs ... --json` per request; here the reads are the same verbs (`list`, `status <epic>`, `schedule`)
run in this process through the `portal.store` loan, so a panel read answers what the verb answers. The panel is
read-only and invents nothing: a date is the schedule's own `start`, `target` or `end`, a spec with none of them is
listed apart and never placed on the calendar, and the critical path and the slip are the schedule's, not derived here. There is no tag filter: although `list --full`
and `status` carry a spec's tags, the panel does not offer one.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timezone
from typing import Any, Mapping

from quenching.common.lent import borrow
from quenching.portal.panel import Link, Metric, Panel, PortalContext, Refused, Summary
from quenching.portal.panels.reading import lane, marked, membership, person_of, progress, wave_title

STORE = "portal.store"
CQ = "cq specs"
ZOOMS = ("week", "month")
#: The history behind the indicators moves by the day: one reading serves this many seconds.
FLOW_SECONDS = 600.0
#: The words of an epic's health, heaviest first.
HEALTH = ("late", "risk", "on-time", "undated")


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
    (triage, design, and a member with no spec yet). A member that only waits for another is not blocked."""
    if member["status"] in ("done", "dropped"):
        return "done"
    row = rows.get(member["spec"] or "", {})
    if member["status"] == "blocked" or member["stage"] == "blocked" or (row.get("tasks") or {}).get("blocked"):
        return "blocked"
    return "build" if lane(member["stage"], marked(row.get("records"))) in ("build", "review") else "design"


def _count(states: list[str]) -> dict[str, int]:
    return {name: states.count(name) for name in ("done", "build", "design", "blocked")}


def _next_step(members: list[dict], rows: Mapping[str, dict]) -> dict[str, str]:
    """The one move the epic waits for, from its members in order: unblock, approve, finish what runs, take the next
    one that waits for nobody; an epic with every member done waits to be closed."""
    free = [m for m in members if not m["waiting_on"]]
    for verb, wanted in (("Destravar", lambda m: m["state"] == "blocked"),
                         ("Aprovar", lambda m: m["stage"] == "ready"),
                         ("Concluir", lambda m: m["state"] == "build"),
                         ("Definir", lambda m: m["state"] == "design")):
        found = next((m for m in free if m["state"] != "done" and wanted(m)), None)
        if found:
            return {"text": f"{verb} {found['title']}", "spec": found["spec"] or ""}
    return {"text": "Concluir o épico" if all(m["state"] == "done" for m in members) else "", "spec": ""}


def _waves(groups: list[str], members: list[dict]) -> list[dict[str, Any]]:
    """Done, blocked and total members per wave, titled from the epic's groups without the number of their heading."""
    waves = []
    for group in sorted({m["group"] for m in members if m["group"] is not None}):
        of = [m for m in members if m["group"] == group]
        waves.append({
            "wave": group, "title": wave_title(groups[group - 1] if 0 < group <= len(groups) else "", group),
            "segments": _count([m["state"] for m in of]),
            "done": sum(1 for m in of if m["status"] == "done"),
            "blocked": sum(1 for m in of if m["status"] != "done" and _blocked(m)),
            "total": len(of),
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
        if m["status"] == "done":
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
    links = (Link("", "Portfólio", "portfolio"), Link("gantt", "Gantt", "gantt"))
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
            raise Refused(422, name, str(payload.get("message") or payload.get("error") or name))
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
                "progress": {k: int(progress.get(k, 0)) for k in ("done", "total", "blocked", "ready")}}

    def _nodes(self, ctx: PortalContext) -> list[dict]:
        return list(self._schedule(ctx).get("nodes") or ())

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

    def _row(self, ctx: PortalContext, summary: Mapping[str, Any], spans: Mapping[str, dict],
             slips: Mapping[str, int], specs: Mapping[str, dict], position: int) -> dict[str, Any]:
        epic_id, title = str(summary["id"]), str(summary.get("title", ""))
        tags = summary.get("tags") or []
        base = {"id": epic_id, "title": title, "position": position, "tags": [tags] if isinstance(tags, str) else tags,
                "team": summary.get("team") or None, "person": person_of(summary)}
        try:
            epic = self._epic(ctx, epic_id)
        except Refused as error:  # one unreadable epic is its own row, never the page's failure
            return {**base, "error": error.message, "waves": [], "mix": {}, "at_risk": [], "dates": None,
                    "progress": None, "segments": _count([]), "health": "undated", "due": None,
                    "next": {"text": "", "spec": ""}, "members": []}
        members = [{**m, "state": _state(m, specs)} for m in epic["members"]]
        dated = [spans[m["spec"]] for m in members if m["spec"] and m["spec"] in spans]
        dates = {"start": min(s["start"] for s in dated), "end": max(s["end"] for s in dated)} if dated else None
        segments = _count([m["state"] for m in members])
        late = any(m["spec"] in slips and m["state"] != "done" for m in members)
        targets = sorted(spans[m["spec"]]["end"] for m in members
                         if m["spec"] in spans and m["state"] != "done")
        due = _day(summary.get("due"))
        health = ("late" if late else "risk" if segments["blocked"] else
                  "on-time" if due or targets else "undated")
        return {**base, "segments": segments, "health": health, "due": due or (targets[0] if targets else None),
                "due_is": "epic" if due else "member", "next": _next_step(members, specs),
                "members": [{k: m[k] for k in ("title", "spec", "group", "state")} for m in members],
                "error": None, "waves": _waves(epic["groups"], members),
                "mix": _mix(members), "at_risk": _risk(members, slips), "dates": dates,
                "progress": epic["progress"]}

    # ── summary ──────────────────────────────────────────────────────────────────────────
    def summary(self, ctx: PortalContext) -> Summary:
        _, rows = self._rows(ctx)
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
        health = {name: sum(1 for r in rows if r["health"] == name) for name in HEALTH}
        done = sum(r["segments"]["done"] for r in rows)
        total = sum(sum(r["segments"].values()) for r in rows)
        found = [Metric(f"Portfólio · {len(rows)} {'épico' if len(rows) == 1 else 'épicos'}", str(health["risk"]),
                        "em risco", f"{health['late']} em atraso · {health['on-time']} no prazo", f"{CQ} schedule",
                        "#/portfolio", (("critical", health["late"]), ("attention", health["risk"]),
                                        ("ok", health["on-time"]), ("unknown", health["undated"])))]
        if total:
            found.append(Metric("Avanço dos épicos", f"{round(100 * done / total)}%", "",
                                f"{done} de {total} specs concluídas", f"{CQ} status", "#/portfolio",
                                (("running", done), ("unknown", total - done))))
        return tuple(found)

    # ── reads ────────────────────────────────────────────────────────────────────────────
    def reads(self):
        return {"portfolio": self.portfolio, "gantt": self.gantt}

    def portfolio(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Every open epic as a row in the ranking's order, the indicators and the open specs outside every epic."""
        specs, rows = self._rows(ctx)
        members = {m["spec"] for r in rows for m in r["members"]}
        composites = self._schedule(ctx).get("composites") or {}
        # The epics' own members, and the stories of the features among them.
        inside = members | {spec for spec, listed in composites.items()
                            if any(c["level"] == "feature" and str(c["epic"]) in members for c in listed)}
        loose = [{"id": s["id"], "title": str(s.get("title") or ""),
                  "lane": "blocked" if (s.get("tasks") or {}).get("blocked")
                  else lane(s.get("stage"), marked(s.get("records"))),
                  "tasks": progress(s.get("tasks")), "team": s.get("team") or None, "person": person_of(s),
                  "due": _day(s.get("due"))}
                 for s in specs.values() if s.get("level") != "epic" and s["id"] not in inside]
        return {"rows": rows, "loose": loose, "indicators": self._indicators(ctx, specs), "checking": self._checking(), "cli": f"{CQ} status <épico> --json"}

    def _rows(self, ctx: PortalContext) -> tuple[dict[str, dict], list[dict]]:
        nodes = self._nodes(ctx)
        spans, slips = self._spans(nodes), self._slips(nodes)
        specs = self._open_specs(ctx)
        return specs, [self._row(ctx, e, spans, slips, specs, n) for n, e in enumerate(self._epics_of(specs), 1)]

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
        nodes_all = list(schedule.get("nodes") or ())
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
        nodes = [n for n in nodes_all if members is None or str(n["id"]) in members]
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
                "state": self._bar_state(node, states, specs),
                "tasks": progress((specs.get(node_id) or {}).get("tasks")),
                "person": person_of(specs.get(node_id) or {}),
                "depends_on": [str(d) for d in node.get("dependsOn") or () if str(d) in shown],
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
        return {
            "groups": groups,
            "bars": bars,
            "edges": [{"from": d, "to": b["id"]} for b in bars for d in b["depends_on"] if d in bar_ids],
            "critical_path": path, "undated": undated,
            "today": datetime.now(timezone.utc).date().isoformat(),
            "zoom": zoom, "epics": epics, "filters": {"epic": epic_id}, "reason": reason,
            "cli": f"{CQ} schedule --all --json",
        }


    @staticmethod
    def _bar_state(node: Mapping[str, Any], states: Mapping[str, str], specs: Mapping[str, dict]) -> str:
        """The bar's color: the member's state in its epic, else the spec's own step; a closed spec is `done`."""
        node_id = str(node["id"])
        if node.get("phase") == "archive":
            return "done"
        if node_id in states:
            return states[node_id]
        row = specs.get(node_id) or {}
        return _state({"status": None, "stage": row.get("stage"), "spec": node_id}, specs)


PANEL = Portfolio()

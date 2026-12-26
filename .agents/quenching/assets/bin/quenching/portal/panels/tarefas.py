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
import json
import math
import re
from contextlib import contextmanager
from datetime import date, timedelta
from functools import partial
from typing import Any, Mapping
from urllib.parse import quote

from quenching.common.dates import today
from quenching.common.leak import guard_text
from quenching.common.lent import borrow
from quenching.portal.panel import Action, Event, InboxItem, Link, Metric, Panel, PortalContext, Refused, Summary
from quenching.portal.panels import marcos, projetos
from quenching.specs.effort import version_of as effort_version
from quenching.specs.parse.sections import approval_version, is_approval_version
from quenching.portal.panels.reading import (LANES, age_days, compositions, health, lane, lines_unread, marked, membership, person_of,
                                             progress, spec_ref, wave_title,
                                             abandoned, delivered, moved, partial as unfinished)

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
#: A checklist or bullet line of an acceptance section.
_CHECK = re.compile(r"^\s*[-*]\s+(?:\[([ xX])\]\s+)?(\S.*)$")
#: The words a refused approval names a change with.
CHANGED = {"spec": "outra spec", "title": "Título", "Problem": "Problema", "Proposal": "Proposta",
           "Out of Scope": "Fora do escopo", "Impact": "Impacto", "Validation": "Critérios de aceite",
           "Design": "Desenho", "Alternatives Considered": "Alternativas consideradas",
           "Open Decisions": "Decisões em aberto", "Risks": "Riscos", "Tasks": "Tasks", "Handoff": "Passagem",
           "Outcome": "Resultado"}
#: How many times a write is sent again when another process wrote the document in between.
ATTEMPTS = 3
#: Epics one person holds in a week before the epic screen says so.
WEEK_LIMIT = 2
#: How far back the Concluída step looks, and how many of its cards carry their detail.
DONE_DAYS = 7
MAX_DONE = 10
MAX_TODAY = 7
#: More archivings than a week holds: the count needs every one of them.
MAX_EVENTS = 100_000
#: The events of the store the home screen names; any other kind of write stays in `cq specs activity`.
_EVENTS = {"create": ("Spec capturada", "unknown"), "archive": ("Spec concluída", "ok"),
           "approved": ("Spec aprovada", "ok"), "branch": ("Construção iniciada", "running"),
           "pr": ("PR aberto", "running"), "merge": ("Mesclada", "ok"), "reviewed": ("Revisada", "running")}



def _version(rows: list[dict]) -> str:
    """A short hash of the open specs' `(id, rank)` pairs: what a rank write must still find."""
    pairs = sorted((str(r["id"]), r["rank"] if r.get("rank") is not None else -1) for r in rows)
    return hashlib.sha256(repr(pairs).encode()).hexdigest()[:16]


def _places(rows: list[dict]) -> dict[str, int]:
    """`{id: n}`: where each open spec that is no epic stands in the whole ranking. The one number a spec has on
    every screen, whatever the filter."""
    ranked = sorted((r for r in rows if not r["is_epic"]),
                    key=lambda r: (r["rank"] is None, r["rank"] or 0, r["id"]))
    return {r["id"]: n for n, r in enumerate(ranked, 1)}


def _wait(item: Mapping[str, Any]) -> dict:
    """One entry of `waiting` in the words of the portal."""
    if item["kind"] == "step":
        due = f", prevista para {item['due']}" if item.get("due") else ", sem data"
        asked = "proposta por um agente, falta uma pessoa confirmar" if item["state"] == "proposed" \
            else "etapa humana em aberto"
        held = {k: [str(i) for i in item[k]] for k in ("specs", "milestones", "projects") if item.get(k)}
        if item.get("holdsNothing"):
            asked, due = "não segura nada", ": as specs dela já não estão abertas"
            held["holdsNothing"] = True
        return {"step": str(item["step"]), **held, "id": f"step-{item['step']}", "title": item["title"],
                "kind": "step", "since": str(item.get("since") or ""), "reason": asked + due, "minutes": None}
    kind = "approval" if item["kind"] == "approval" else "decision"
    target = {k: str(item[k]) for k in ("spec", "milestone", "project") if item.get(k) is not None}
    if item.get("note"):
        asked = "pergunta sem resposta" if item["kind"] == "question" else "decisão aberta"
        reason = f"{asked}: {item['reason']}"
        target.update(note=str(item["note"]), subject=item["kind"])
    elif item["kind"] == "approval":
        reason = "pronta e sem aprovação"
        target.update(version=item.get("version"))
    elif item.get("openBlock"):
        reason = f"bloqueada: {item['openBlock']}"
    elif item.get("malformed"):
        line = item["malformed"]
        reason = f"linha {line['line']} não é lida como tarefa: {line['text']}"
    else:
        reason = "bloqueada, espera uma decisão"
    ident = target.get("note") or target.get("spec") or target.get("milestone") or target.get("project")
    return {**target, "id": f"{kind}-{ident}", "title": item["title"], "kind": kind,
            "since": str(item.get("since") or ""), "reason": reason, "minutes": item.get("minutes")}


def _by_spec(waits: list[dict], concluded: set[str]) -> list[dict]:
    """The waits of an epic, one per spec, as `waiting` counts them, each with its `label` and its
    `notes` (where a reply route attaches). A concluded spec keeps only an open question."""
    held: dict[str, list[dict]] = {}
    for wait in waits:
        if wait.get("note") or wait["spec"] not in concluded:
            held.setdefault(wait["spec"], []).append(wait)
    out = []
    for spec, mine in held.items():
        notes = [{"note": w["note"], "reason": w["reason"]} for w in mine if w.get("note")]
        # An approval or a block says more than a question; a question alone is not a block.
        first = min(mine, key=lambda w: bool(w.get("note")))
        kind = "question" if first.get("note") else first["kind"]
        asked = f"{len(notes)} pergunta{'s' if len(notes) > 1 else ''}" if notes else ""
        state = {"approval": "para aprovar", "decision": "bloqueada"}.get(kind, "")
        reason = first["reason"]
        if len(notes) > 1:
            reason = f"{asked} sem resposta" if kind == "question" else f"{reason} · {asked} sem resposta"
        out.append({"spec": spec, "id": f"spec-{spec}", "title": first["title"], "kind": kind,
                    "since": mine[0]["since"], "reason": reason, "questions": len(notes),
                    "label": " · ".join(x for x in (state, asked) if x), "notes": notes})
    return out


def _where(wait: Mapping[str, Any]) -> tuple[str, str]:
    """`(label, href)` of what a wait sits on; a human step's is the first thing that waits for it."""
    if wait.get("step"):
        held = next(({name: wait[key][0]} for key, name in
                     (("specs", "spec"), ("milestones", "milestone"), ("projects", "project")) if wait.get(key)), None)
        if held is None:     # a file edited by hand: listed, with nowhere to send the reader
            return "sem vínculo", "#/tarefas"
        label, href = _where(held)
        return label if wait.get("holdsNothing") else f"{label} espera", href
    if wait.get("spec"):
        return f"#{wait['spec']}", f"#/tarefas/spec:{wait['spec']}"
    if wait.get("milestone"):
        return f"marco {wait['milestone']}", f"#/portfolio/marcos/{quote(wait['milestone'])}"
    return f"projeto {wait['project']}", f"#/portfolio/projeto/{quote(wait['project'])}"


def _why(placed: Mapping[str, Any], names: Mapping[str, str]) -> str:
    """Why the ranking put a spec where it is, in words, from the fields of its `rank` row."""
    service = placed.get("service") or {}
    tier, held = placed.get("tier"), service.get("direction") or {}
    due = str(service.get("due") or "")
    day = f"{due[8:10]}.{due[5:7]}.{due[:4]}" if due else ""
    worth = f"WSJF {service['wsjf']}" if service.get("wsjf") is not None else "sem custo de atraso"
    if tier == 0:
        return "Urgente" + (f", prazo {day}" if day else "")
    if tier == 1:
        return f"Prazo fixo {day}"
    if tier == 4:
        return f"Intangível · {worth}"
    if tier == 2 and held:
        ident = str(held.get("milestone"))
        said = f"Marco {names.get(ident, ident)} ({held.get('position')}º na fila)"
        motive = " ".join(str(held.get("motive") or "").split())
        if motive:
            said += f": {motive}"
        if held.get("via") not in (None, "direct"):
            via = {"dependency": "é preciso para a", "feature": "pela feature", "epic": "pelo épico"}
            said += f" · {via.get(held['via'], held['via'])} #{held.get('because')}"
        return f"{said} · {worth}"
    return f"Sem marco · {worth}"


def _text(body: Mapping[str, Any], name: str, limit: int) -> str:
    value = body.get(name)
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        raise Refused(422, "sp-portal-bad-input", f"`{name}` is required")
    if len(text) > limit:
        raise Refused(422, "sp-portal-bad-input", f"`{name}` is longer than {limit} characters")
    return text


def text_fields(body: Mapping[str, Any], *names: str) -> None:
    """Refuse a field that came with another type than text; an absent or null one passes."""
    for name in names:
        if body.get(name) is not None and not isinstance(body[name], str):
            raise Refused(400, "sp-portal-bad-type", f"`{name}` é texto")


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


def _group(row: Mapping[str, Any]) -> list:
    """What the ranking orders before `priority.level` (the row's `group`): a move only holds
    among specs that share it."""
    return row.get("group") or []


def _ahead(moved: list, anchor: list) -> str:
    """What orders `moved` and `anchor` apart before `priority.level`: the first part of their `rank_group` that
    differs (tier, due, milestone order, WSJF). Tier 2 is the scope of a milestone, 3 the specs with none."""
    tier, due, milestone = (moved[n:n + 1] != anchor[n:n + 1] for n in range(3))
    if tier:
        return "a ordem dos marcos" if {moved[0], anchor[0]} == {2, 3} else "a classe de serviço"
    if due:
        return "o prazo"
    if milestone:
        return "a ordem dos marcos"
    return "o tempo de agente" if moved[:5] == anchor[:5] and moved[5:] != anchor[5:] else "o WSJF"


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

def blocked(row: Mapping[str, Any]) -> bool:
    """The one answer the panels give to "is it blocked?", over a `list` or a `status` row: a `[!]` task, an open
    block or a task line the grammar does not read (`malformedTasks`, spec 2563)."""
    lines = row.get("malformedTasks") or (row.get("promote") or {}).get("malformedTasks")
    return bool((row.get("tasks") or {}).get("blocked") or row.get("openBlock") or _malformed(lines))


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

    def _agent_run(self) -> bool:
        return bool(self.loan().agent_run())

    @staticmethod
    def _approve_how(spec_id: str = "<id>") -> str:
        """Why a portal an agent runs takes no approval, and how a person gives it."""
        return ("Este portal roda dentro de um agente, que não aprova por uma pessoa. Para aprovar, abra você o portal "
                f"(`cq portal serve`, num terminal seu) ou rode `{CQ} record {spec_id} approved --set=by=human`.")

    def _rights(self, ctx: PortalContext, spec_id: str = "<id>") -> dict[str, Any]:
        writable, agent = not ctx.read_only, self._agent_run()
        return {"writable": writable, "can_approve": writable and not agent,
                **({"approve_how": self._approve_how(spec_id)} if writable and agent else {}),
                "store": "store só leitura" if ctx.read_only else "store de specs"}

    def _ranked(self, ctx: PortalContext) -> list[dict]:
        return list(self._verb(ctx, "rank")["specs"])

    def _open(self, ctx: PortalContext) -> list[dict]:
        """Every open spec: the full list's row, with the ranking's rank and priority. A spec with a
        blocked task (`- [!]`), an open block or a task line the grammar does not read (`malformedTasks`, spec 2563)
        stands in the `blocked` column, as the verbs derive no such stage."""
        ranks = {str(r["id"]): r for r in self._ranked(ctx)}
        rows = []
        for row in self._verb(ctx, "list", "--full")["specs"]:
            if row.get("phase", "plans") != "plans":
                continue
            ranked = ranks.get(str(row["id"]), {})
            malformed = _malformed(row.get("malformedTasks"))
            derived = row.get("stage") or ranked.get("stage")
            stage = "blocked" if blocked(row) else derived
            records = marked(row.get("records"))
            rows.append({**row, "id": str(row["id"]), "stage": stage, "malformed": malformed,
                         "rank": ranked.get("rank"), "priority": ranked.get("priority"),
                         "placed": {k: ranked.get(k) for k in ("tier", "service")},
                         "is_epic": row.get("level") == "epic",
                         "records": records, "lane": lane(derived, records)})
        return rows

    def _waiting(self, ctx: PortalContext, payload: Mapping[str, Any] | None = None) -> list[dict]:
        """Everything `waiting` lists, each thing once (the verb repeats it under each person), oldest first. The
        rule is the verb's; a screen about some specs picks theirs out."""
        found: dict[tuple, dict] = {}
        for group in (payload or self._verb(ctx, "waiting", "--versions"))["groups"]:
            for item in group["items"]:
                wait = _wait(item)
                found.setdefault((item["kind"], wait["id"]), wait)
        return sorted(found.values(), key=lambda w: (w["since"], w["id"]))

    def _composites(self, ctx: PortalContext) -> dict[str, list[dict]] | None:
        """Member id -> the composites that list it, each with its level (`schedule --all`). `None`
        when the store answers no index: no card then claims to be without a feature or an epic.
        A dependency cycle still answers the index, under exit 1."""
        _code, payload = self.loan().verb(ctx.root, ["schedule", "--all"], None)
        return payload.get("composites")

    def _subjects(self, ctx: PortalContext,
                  config: Mapping[str, Any] | None = None) -> tuple[list[dict[str, str]], str]:
        """The subjects the store declares, as `{id, name}`, and the one a capture takes by default."""
        config = config if config is not None else self._verb(ctx, "config")
        declared = config.get("subjects") or {}
        default = (config.get("azurePlacement") or {}).get("defaultSubject")
        return ([{"id": key, "name": str(value.get("name") or key)} for key, value in declared.items()],
                default if default in declared else "")

    # ── summary and inbox ────────────────────────────────────────────────────────────────
    def summary(self, ctx: PortalContext) -> Summary:
        rows = self._open(ctx)
        waiting = self._waiting(ctx)
        specs = [s for s in rows if not s["is_epic"]]
        return Summary("attention" if waiting else "ok", len(waiting),
                       f"{len(specs)} abertas · {len(waiting)} esperando decisão", self.source,
                       metrics=self._metrics(ctx, specs, waiting))

    def _metrics(self, ctx: PortalContext, specs: list[dict], waiting: list[dict]) -> tuple[Metric, ...]:
        """The home screen's numbers of this front."""
        lanes = {name: sum(1 for s in specs if s["lane"] == name) for name, _ in LANES}
        blocked = sum(1 for s in specs if s["stage"] == "blocked")
        found = [
            Metric("Specs", str(len(waiting)), "decisão sua" if len(waiting) == 1 else "decisões suas",
                   f"{lanes['build']} em execução · {blocked} {'bloqueada' if blocked == 1 else 'bloqueadas'}", f"{CQ} rank", "#/tarefas/board",
                   waits=bool(waiting)),
            Metric("Specs abertas", str(len(specs)), "",
                   f"{lanes['triage']} em triagem · {lanes['design']} em desenho · {lanes['review']} em revisão",
                   f"{CQ} list", "#/tarefas/board",
                   (("running", lanes["build"] + lanes["review"]), ("design", lanes["triage"] + lanes["design"]))),
        ]
        closed = self._delivered_since(ctx, DONE_DAYS)
        if closed is not None:
            found.append(Metric("Concluídas", str(len(closed)), "", f"nos últimos {DONE_DAYS} dias",
                                f"{CQ} activity"))
        return tuple(found)

    def _everything(self, ctx: PortalContext) -> dict[str, dict]:
        """`{id: row}` of every spec, open and archived, as the store holds it now: a release by stages reopens an
        archived one, so no reading of the archive outlives its request."""
        return {str(r["id"]): r for r in self._verb(ctx, "list", "--full", "--phase", "all")["specs"]}

    def _delivered_since(self, ctx: PortalContext, days: int) -> list[tuple[dict, str]] | None:
        """`(row, at)` of the specs delivered now whose latest archiving falls in the last `days`, newest first, each
        once; the home count and the Concluída cards are both this list. None on a store that keeps no activity feed."""
        since = (date.fromisoformat(today()) - timedelta(days=days)).isoformat()
        try:
            feed = self._verb(ctx, "activity", "--kind", "archive", "--since", since, "--limit", str(MAX_EVENTS))
        except Refused:
            return None
        rows = self._everything(ctx)
        found: dict[str, tuple[dict, str]] = {}
        for event in reversed(feed.get("events") or ()):
            spec_id = str(event.get("spec") or "")
            if spec_id in rows and delivered(rows[spec_id]):
                found.setdefault(spec_id, (rows[spec_id], str(event.get("at") or "")))
        return list(found.values())

    def today(self, ctx: PortalContext) -> list[Event]:
        """What the store recorded today, one line per spec and kind, newest first."""
        try:
            feed = self._verb(ctx, "activity", "--since", today(), "--limit", "200")
        except Refused:
            return []
        rows = self._everything(ctx)
        found, seen = [], set()
        for event in reversed(feed.get("events") or ()):
            spec_id = str(event.get("spec") or "")
            row = rows.get(spec_id) or {}
            kinds = [event.get("kind"), *(event.get("fields") or ())]
            if row.get("phase") != "archive":   # reopened since: it is not concluded now
                kinds = [k for k in kinds if k != "archive"]
            kind = next((k for k in kinds if k in _EVENTS), None)
            if kind is None or not spec_id or (kind, spec_id) in seen:
                continue
            seen.add((kind, spec_id))
            title, state = _EVENTS[kind]
            if kind == "archive" and not delivered(row):
                title, state = "Spec abandonada", "unknown"
            actor = f" · {event['actor']}" if event.get("actor") else ""
            found.append(Event(str(event.get("at") or ""), title,
                               f"#{spec_id} {row.get('title') or ''}{actor}", f"#/tarefas/spec:{spec_id}",
                               state))
            if len(found) == MAX_TODAY:
                break
        return found

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        agent = self._agent_run()     # then no one-click approval: the spec's own screen says how a person approves
        return [
            InboxItem(self.id, w["id"], w["title"], text=f"{_where(w)[0]} · {w['reason']}",
                      href=_where(w)[1], since=w["since"], kind=w["kind"],
                      action={"label": "Aprovar", "write": "approve", "body": {"spec": w["spec"], "version": w["version"]}}
                      if w["kind"] == "approval" and not agent else {})
            for w in self._waiting(ctx)
        ]

    # ── reads ────────────────────────────────────────────────────────────────────────────
    def reads(self):
        return {"board": self.board, "spec": self.spec, "epics": self.epics, "epic": self.epic,
                "decide": self.decide, "effort": self.effort, "effort-epic": self.effort_epic}

    def board(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """The open specs as stage columns and as steps, in rank order, filtered by `project`, `epic`, `tag`, `type`,
        `team`, `person` and `q`; the Concluída step holds what the store archived in the last `DONE_DAYS` days."""
        everything = self._open(ctx)
        comps, unread = compositions(partial(self._verb, ctx), everything)
        composites = self._composites(ctx)
        epics = membership(comps, everything, unread, composites)
        specs = [s for s in everything if not s["is_epic"]]
        epic, tag, text = query.get("epic", ""), query.get("tag", ""), query.get("q", "").strip().lower()
        kind = query.get("type", "")
        wanted = query.get("milestone", "")
        config = self._verb(ctx, "config")
        milestones = marcos.Milestones(self._verb, ctx, config)
        waiting_on: dict[str, list[str]] = {}
        short = False       # the filter's epic was not read whole: what is counted is a floor
        if epic:
            try:
                comp = self._composition(ctx, spec_ref(epic, "epic"))
                items, short = comp["items"], bool(comp.get("malformedTasks"))
            except Refused:
                if composites is None or spec_ref(epic, "epic") not in {e["id"] for e in unread}:
                    raise
                items, short = [], True
            waiting_on = {str(i["spec"]): [str(a) for a in i.get("waitingOn") or ()] for i in items if i.get("spec")}
            # The epic's own members, and the stories of the features among them.
            own = set(waiting_on) | {member for member, listed in (composites or {}).items() if short
                                     and any(str(c["epic"]) == spec_ref(epic, "epic") for c in listed)}
            inside = own | {member for member, listed in (composites or {}).items()
                            if any(c["epic"] in own and c["level"] == "feature" for c in listed)}
            specs = [s for s in specs if s["id"] in inside]
        project = query.get("project", "")
        within = projetos.scope(self._verb, ctx, project)
        if within is not None:
            specs = [s for s in specs if s["id"] in within]
        if tag:
            specs = [s for s in specs if tag in _tags(s)]
        if kind:
            specs = [s for s in specs if s.get("workItemType") == kind]
        if wanted:
            specs = [s for s in specs if wanted in milestones.by_spec.get(s["id"], ())]
        team, person = query.get("team", ""), query.get("person", "")
        teams = sorted({str(s["team"]) for s in specs if s.get("team")})
        offered_people = sorted({p for s in specs if (p := person_of(s))})
        if team:
            specs = [s for s in specs if s.get("team") == team]
        if person:
            specs = [s for s in specs if person_of(s) == person]
        if text:
            specs = [s for s in specs if text in s["title"].lower() or text in (s["id"], f"#{s['id']}")]
        stages = list(STAGES) + sorted({s["stage"] or "unknown" for s in specs} - set(STAGES))
        ordered = sorted(specs, key=lambda s: (s["rank"] is None, s["rank"] or 0, s["id"]))
        labels = marcos.type_names(config)
        people, team_of = marcos.people_names(config), marcos.team_names(config)
        titles = {s["id"]: str(s.get("title") or "") for s in everything}
        waits = {w.get("spec") for w in self._waiting(ctx)}
        cards = [self._card(s, waiting_on, epics, waits, composites, labels) for s in ordered]
        names, places = {m["id"]: m["name"] for m in milestones.list}, _places(everything)
        for card, row in zip(cards, ordered):
            self._name(card, titles, team_of, people, milestones)
            card["reason"], card["place"] = _why(row["placed"], names), places[card["id"]]
        columns = [{"stage": stage, "cards": [c for c in cards if c["stage"] == stage]} for stage in stages]
        lanes = [{"lane": name, "title": title, "cards": [c["id"] for c in cards if c["lane"] == name]}
                 for name, title in LANES if name != "done"]
        filtered = bool(project or epic or tag or kind or wanted or team or person or text)
        closed = None if filtered else self._delivered_since(ctx, DONE_DAYS)
        done = [self._done_card(row, at, epics, composites, labels) for row, at in (closed or ())[:MAX_DONE]]
        for card in done:
            self._name(card, titles, team_of, people, milestones)
        if closed is not None:
            lanes.append({"lane": "done", "title": dict(LANES)["done"], "cards": [], "count": len(closed),
                          "days": DONE_DAYS})
        subjects, default_subject = self._subjects(ctx, config)
        # The catalogue, plus whatever an open spec still carries that it no longer declares. A spec
        # typed `epic` is no card, so the type is never offered.
        used = {str(s["workItemType"]) for s in everything if not s["is_epic"] and s.get("workItemType")}
        offered = (set(labels) - {"epic"}) | used
        return {
            "subjects": subjects, "default_subject": default_subject,
            "columns": columns, "lanes": lanes, "done": done,
            "teams": teams, "people": offered_people, "team_names": team_of, "person_names": people,
            "milestones": [milestones.chip(m["id"]) for m in milestones.list],
            "total": len([s for s in everything if not s["is_epic"]]),
            "shown": len(specs),
            "epics": [{"id": s["id"], "title": s["title"]} for s in everything if s["is_epic"]],
            "tags": sorted({t for s in everything for t in _tags(s)}),
            "types": sorted(({"id": k, "name": marcos.type_label(labels, k)} for k in offered), key=lambda t: t["name"].lower()),
            "projects": projetos.listing(self._verb, ctx),
            "filters": {"project": project, "epic": epic, "tag": tag, "type": kind, "milestone": wanted, "team": team, "person": person,
                        "q": query.get("q", "")},
            "epics_unread": unread, "partial": short,
            "version": _version(everything),
            "cli": f"{CQ} rank --json",
            **self._rights(ctx),
        }

    @staticmethod
    def _name(card: dict, titles: Mapping[str, str], teams: Mapping[str, str], people: Mapping[str, str],
              milestones: marcos.Milestones) -> None:
        """The words a card shows beside its ids: feature titles, the team and person names, the milestones."""
        card["feature_titles"] = [{"id": f, "title": titles.get(f, f"#{f}")} for f in card.get("features") or ()]
        card["team_name"] = teams.get(card["team"], card["team"]) if card.get("team") else None
        card["person_name"] = people.get(card["assignee"], card["assignee"]) if card.get("assignee") else None
        card["milestones"] = milestones.of(card["id"])

    @staticmethod
    def _card(spec: dict, waiting_on: Mapping[str, list[str]], epics: Mapping[str, dict],
              waits: set[str], composites: Mapping[str, list[dict]] | None,
              labels: Mapping[str, str]) -> dict[str, Any]:
        after = list(waiting_on.get(spec["id"], ()))
        kind = spec.get("workItemType")
        return {
            "id": spec["id"], "title": spec["title"], "stage": spec["stage"] or "unknown", "rank": spec["rank"],
            "type": marcos.type_label(labels, kind), "type_id": kind,
            "complexity": _complexity(spec), "lane": spec["lane"],
            **_place(spec["id"], spec.get("level"), composites),
            "epic": epics.get(spec["id"]), "tasks": progress(spec.get("tasks")),
            "team": spec.get("team") or None, "age_days": age_days(spec.get("date")),
            "waits": spec["id"] in waits, "due": spec.get("due") or None,
            "assignee": person_of(spec), "tags": _tags(spec),
            "claimed": _claimed(spec.get("claim")),
            "blocked": spec["stage"] == "blocked" or bool(after), "waiting_on": after,
            "waits_for": [str(s["name"]) for s in spec.get("waitsFor") or ()],
            "approved": "approved" in spec["records"], "malformed": spec.get("malformed") or [],
            **({"block_reason": spec["openBlock"]["reason"]} if spec.get("openBlock") else {}),
        }

    def _done_card(self, row: Mapping[str, Any], at: str, epics: Mapping[str, dict],
                   composites: Mapping[str, list[dict]] | None, labels: Mapping[str, str]) -> dict[str, Any]:
        spec_id, kind = str(row["id"]), row.get("workItemType")
        return {"id": spec_id, "title": str(row.get("title") or ""), "lane": "done",
                "type": marcos.type_label(labels, kind), "type_id": kind,
                **_place(spec_id, row.get("level"), composites),
                "epic": epics.get(spec_id), "tasks": progress(row.get("tasks")), "tags": _tags(row),
                "team": row.get("team") or None, "assignee": person_of(row),
                "complexity": _complexity(row.get("records") or {}), "age_days": age_days(at)}

    def _okrs(self, ctx: PortalContext, spec_id: str) -> list[dict[str, Any]]:
        """The key results the spec contributes to, each row as `cq specs okrs` answers it."""
        return [{**row, "objective": str(o["id"]), "objectiveName": str(o.get("name") or o["id"]),
                 "resultName": str(r.get("name") or r.get("id"))}
                for o in self._verb(ctx, "okrs").get("okrs") or () for r in o.get("keyResults") or ()
                if isinstance(r, dict) for row in r.get("contributions") or () if str(row.get("spec")) == spec_id]

    def _bodies(self, ctx: PortalContext, spec_id: str, headings: list[str]) -> tuple[dict[str, str], dict[str, str]]:
        """`({heading: stored text}, {heading: why it was not read})`. All in one call; only when it is refused is
        each asked alone, so one section that cannot be read costs its own place and no other."""
        try:
            shown = self._verb(ctx, "section", spec_id, ",".join(headings)) if headings else {}
        except Refused as error:
            if len(headings) == 1:
                return {}, {headings[0]: error.message}
            stored, unread = {}, {}
            for heading in headings:
                body, missed = self._bodies(ctx, spec_id, [heading])
                stored.update(body)
                unread.update(missed)
            return stored, unread
        return {s["heading"]: str(s.get("body") or "") for s in shown.get("sections") or ()}, {}

    def spec(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """One spec: sections with their markdown, tasks, discoveries, decisions, records and links. What could not
        be read is named in `unread`, `{heading: why}`, and the rest is answered."""
        spec_id = spec_ref(query.get("id"))
        status = self._verb(ctx, "status", spec_id)
        states = {s["heading"]: s["state"] for s in status.get("sections") or ()}
        filled = [h for h, state in states.items() if state == "filled"]
        stored, missed = self._bodies(ctx, spec_id, filled)
        bodies = {h: body.strip() for h, body in stored.items()}    # for the screen alone
        unread = {h: why for h, why in missed.items() if h != "Tasks"}      # the tasks come from `show`
        try:
            tasks = self._verb(ctx, "show", spec_id).get("tasks") or ()
        except Refused as error:
            tasks, unread["Tasks"] = (), error.message
        shas = {c["id"]: c["commit"] for c in (status.get("tasks") or {}).get("commits") or ()}
        order = [h for h in SECTIONS if h in states or h in bodies]
        order += [h for h in [*states, *bodies] if h not in order]
        found = bodies.get("Discoveries", "")
        records = {k: v for k, v in (status.get("records") or {}).items() if v}
        kind = self._verb(ctx, "type", spec_id).get("workItemType")
        labels = marcos.type_names(self._verb(ctx, "config")) if kind else {}
        branch, pr = _record(records, "branch"), _record(records, "pr")
        ready = status.get("ready") or {}
        rows = self._open(ctx)
        places = _places(rows)
        composites = self._composites(ctx)
        comps, epics_unread = compositions(partial(self._verb, ctx), rows)
        epics = membership(comps, rows, epics_unread, composites)
        # An approval or a block says more than a note on the same spec.
        mine = [w for w in self._waiting(ctx) if w.get("spec") == str(status["id"])]
        waiting = min(mine, key=lambda w: bool(w.get("note")), default=None)
        config = self._verb(ctx, "config")
        milestones = marcos.Milestones(self._verb, ctx, config)
        titles = {r["id"]: str(r.get("title") or "") for r in rows}
        serves = []
        for ident in milestones.by_spec.get(str(status["id"]), ()):
            m = milestones.index[ident]
            row = m["rows"][str(status["id"])]
            serves.append({**milestones.chip(ident), "why": marcos.why(row), "situation": m["situation"],
                           "forecast": m["forecast"]})
        node = self._schedule_nodes(ctx).get(str(status["id"])) or {}
        planned = node.get("end") or node.get("target")
        service = status.get("service") or {}
        people, team_of = marcos.people_names(config), marcos.team_names(config)
        who, team = person_of(status), status.get("team")
        epic = epics.get(str(status["id"]))
        if epic is None:   # a story of a feature belongs to the epic that lists the feature
            above = [str(c["epic"]) for f in (composites or {}).get(str(status["id"])) or () if f["level"] == "feature"
                     for c in composites.get(str(f["epic"])) or () if c["level"] == "epic"]
            if above:
                epic = {"id": above[0], "title": titles.get(above[0], f"#{above[0]}"), "wave": 0}
        gone = abandoned({"phase": status.get("phase"), "outcome": records.get("outcome")})
        rights = self._rights(ctx, str(status["id"]))
        if missed and rights["can_approve"]:
            rights.update(can_approve=False, approve_how="Uma seção desta spec não foi lida, e só se aprova o texto "
                                                         "inteiro: leia de novo antes de aprovar.")
        return {
            "lane": "dropped" if gone else "blocked" if status.get("phase", "plans") == "plans" and blocked(status)
                    else lane(status.get("stage"), marked(records)),
            "trail": self._trail(status, records, gone),
            "epic": epic, "created": str(status.get("date") or ""),
            "commits": len({c["commit"] for c in (status.get("tasks") or {}).get("commits") or ()}),
            "age_days": age_days(status.get("date")), "team": team_of.get(team, team) if team else None,
            "planned": str(planned)[:10] if planned else None,
            "due": service.get("due") or None, "due_via": service.get("dueVia"),
            "okrs": self._okrs(ctx, str(status["id"])) if status.get("objectives") else [],
            "milestones": serves, "all_milestones": [milestones.chip(m["id"]) for m in milestones.list],
            "feature_titles": [{"id": str(c["epic"]), "title": titles.get(str(c["epic"]), f"#{c['epic']}")}
                               for c in (composites or {}).get(str(status["id"]), ()) if c["level"] == "feature"],
            "rank": places.get(str(status["id"])), "open": len(places),
            "waiting": waiting, **self._links(ctx, str(status["id"]), rows),
            "steps": projetos.step_rows(status.get("steps"), people),
            "id": str(status["id"]), "title": status.get("title", ""), "stage": status.get("stage"),
            "phase": status.get("phase", "plans"), "complexity": _complexity(records),
            "type": marcos.type_label(labels, kind), "type_id": kind,
            "assignee": people.get(who, who) if who else None, "claimed": _claimed(status.get("claim")),
            **_place(str(status["id"]), status.get("level"), composites),
            "tags": _tags(status), "ready": bool(ready.get("ok")), "missing": list(ready.get("missing") or ()),
            "approved": bool(records.get("approved")),
            # Of the stored text this answer was built from, never of a later read nor of the trimmed `bodies`.
            # None when a section was not read: nobody approves a text the screen did not show.
            "version": None if missed else approval_version(status["id"], status.get("title", ""), stored, ctx.root),
            "sections": [{"heading": h, "state": "unread" if h in unread else states.get(h, "filled"),
                          "body": bodies.get(h, "")}
                         for h in dict.fromkeys(order) if h != "Discoveries"],
            "tasks": [{"id": str(t.get("id", "")), "checked": str(t.get("state", " ")).strip().lower() == "x",
                       "text": str(t.get("text", "")), **({"commit": shas[t["id"]]} if t.get("id") in shas else {}),
                       **({"blocked": True} if str(t.get("state", "")).strip() == "!" else {})} for t in tasks],
            "discoveries": [d for d in _bullets(found) if not d.startswith("decision:")],
            "decisions": [d.removeprefix("decision:").strip() for d in _bullets(found) if d.startswith("decision:")],
            "records": records,
            "links": {"branch": str(branch.get("work") or ""), "base": str(branch.get("base") or ""),
                      "pr": _http(pr.get("url")), "pr_number": str(pr.get("number") or "")},
            "cli": f"{CQ} show {status['id']} --json",
            **({"malformedTasks": lines} if (lines := _malformed((status.get("promote") or {}).get("malformedTasks")))
               else {}),
            **({"unread": unread} if unread else {}),
            **rights,
        }

    @staticmethod
    def _trail(status: Mapping[str, Any], records: Mapping[str, Any], gone: bool) -> list[dict[str, str]]:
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
            found.append({"step": name, "title": "Abandonada" if gone and name == "done" else title, "state": state,
                          "note": notes[name] if here <= 0 else ""})
        return found

    def _links(self, ctx: PortalContext, spec_id: str, rows: list[dict]) -> dict[str, list[dict]]:
        """What `spec_id` depends on and what waits for it, from the schedule's own edges."""
        try:
            nodes = {str(n["id"]): n for n in self._verb(ctx, "schedule", "--all").get("nodes") or ()}
        except Refused:
            return {"depends_on": [], "dependents": []}
        steps = {r["id"]: "blocked" if r["stage"] == "blocked" else r["lane"] for r in rows}

        needs = [str(d) for d in (nodes.get(spec_id) or {}).get("dependsOn") or ()]
        waiting = [i for i, n in nodes.items() if spec_id in map(str, n.get("dependsOn") or ())]
        closed = {i for i in (*needs, *waiting) if (nodes.get(i) or {}).get("phase") == "archive"}
        everything = self._everything(ctx) if closed else {}

        def row(other: str) -> dict[str, str]:
            done = "dropped" if abandoned(everything.get(other) or {}) else "done"
            return {"id": other, "title": str((nodes.get(other) or {}).get("title") or ""),
                    "lane": steps.get(other) or (done if other in closed else "")}

        return {"depends_on": [row(d) for d in needs], "dependents": [row(i) for i in waiting]}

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
        comp = self._composition(ctx, spec_ref(query.get("id")))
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
        own = {m["spec"] for m in members}
        waits = _by_spec([w for w in self._waiting(ctx) if w.get("spec") in own],
                         {m["spec"] for m in members if m["done"]})
        for m in members:
            row = rows.get(m["spec"]) or {}
            m.update(lane="done" if m["done"] else "unread" if m["status"] == "unreadable" else "blocked" if row.get("stage") == "blocked" else row.get("lane", ""),
                     tasks=progress(row["tasks"]) if row.get("tasks") else None, team=row.get("team") or None,
                     assignee=person_of(row), age_days=age_days(row["date"]) if row.get("date") else None,
                     due=row.get("due") or None)
            m["blocked"] = m["blocked"] or bool(row.get("openBlock"))
        epic_id = str(status["id"])
        features, loose_stories, releases = self._features(ctx, members, rows)
        nodes, undated = self._dates(ctx)
        self._detail(ctx, features, loose_stories, nodes, waits)
        self._ties(members, features, [*loose_stories, *releases], nodes)
        ranked = sorted((r for r in rows.values() if r["is_epic"]), key=lambda r: (r["rank"] is None, r["rank"] or 0))
        order = [r["id"] for r in ranked]
        texts = self._texts(ctx, status)
        counts = comp.get("progress") or {}
        ready_rows = [_CHECK.match(line) for line in texts.get("Validation", "").splitlines()]
        config = self._verb(ctx, "config")
        who, team = person_of(status), status.get("team")
        due = (status.get("service") or {}).get("due") or None
        lines = _malformed(comp.get("malformedTasks"))
        judged = [(s["spec"] or s["label"], "blocked" if s.get("status") == "blocked" else s["lane"])
                  for s in (*features, *(s for f in features for s in f["stories"]), *loose_stories, *releases)]
        return {
            "health": health(judged, nodes, due, [*undated, *([lines_unread(len(lines))] if lines else [])]),
            "position": order.index(epic_id) + 1 if epic_id in order else None,
            "created": str(status.get("date") or ""), "tags": _tags(status),
            "team": marcos.team_names(config).get(team, team) if team else None,
            "assignee": marcos.people_names(config).get(who, who) if who else None, "due": due,
            "objective": texts.get("Proposal") or texts.get("Problem") or "", "done_when": texts.get("Validation", ""),
            "criteria": [{"done": (m.group(1) or "").lower() == "x", "text": m.group(2)} for m in ready_rows if m],
            "waiting": waits, "features": features, "loose_stories": loose_stories, "releases": releases,
            "teams": self._epic_teams(ctx, team, features, loose_stories, releases, rows, nodes),
            "subjects": self._subjects(ctx, config)[0], "default_subject": self._subjects(ctx, config)[1],
            **self._rights(ctx),
            "command": marcos.ready_command([{"id": s["spec"], "stage": s["stage"], "blocked": s["blocked"],
                                              "done": s["done"]}
                                             for s in [*loose_stories, *releases,
                                                       *(x for f in features for x in f["stories"])]]),
            "groups": [{"wave": int(g.get("group") or 0), "title": wave_title(g.get("title"), int(g.get("group") or 0))}
                       for g in comp.get("groups") or ()],
            "id": epic_id, "title": status.get("title", ""), "stage": status.get("stage"),
            "level": comp.get("level"),
            "waves": [str(g.get("title", "")) for g in comp.get("groups") or ()], "members": members,
            "edges": [{"from": a, "to": m["label"]} for m in members for a in m["after"]],
            "progress": {k: int(counts.get(k, 0)) for k in ("done", "total", "blocked", "ready")},
            "critical_path": [str(c) for c in comp.get("criticalPath") or ()],
            "malformedTasks": lines,
            "cli": f"{CQ} status {status['id']} --json",
        }

    def _features(self, ctx: PortalContext, members: list[dict],
                  rows: Mapping[str, dict]) -> tuple[list[dict], list[dict], list[dict]]:
        """The epic's members split into features, each with its stories, the stories with no feature and the
        releases, which are neither. Each carries its type, the milestones it serves, its team and person."""
        config = self._verb(ctx, "config")
        milestones = marcos.Milestones(self._verb, ctx, config)
        labels, people, teams = (marcos.type_names(config), marcos.people_names(config),
                                 marcos.team_names(config))
        archived = {str(r["id"]): r for r in self._verb(ctx, "list", "--full", "--phase", "all")["specs"]}

        composites = self._composites(ctx) or {}

        def story(member: dict) -> dict:
            spec = member["spec"]
            row = rows.get(spec) or archived.get(spec) or {}
            kind, who, team = row.get("workItemType"), person_of(row), row.get("team")
            dropped = abandoned(row)
            done = member["done"] or (row.get("phase") == "archive" and not dropped)
            # Written on the member itself too: the graph of the epic reads the same answer.
            member.update(dropped=dropped, done=done, blocked=member["blocked"] and not dropped and not done,
                          lane="dropped" if dropped else "done" if done else member["lane"])
            return {**member, "type": marcos.type_label(labels, kind), "type_id": kind,
                    "level": row.get("level") or "story",
                    "milestones": milestones.of(spec), "team": teams.get(team, team) if team else None,
                    "assignee": people.get(who, who) if who else None,
                    "tasks": member.get("tasks") or (progress(row.get("tasks")) if row.get("tasks") else None)}

        features, loose, releases = [], [], []
        for member in members:
            spec = member["spec"]
            if not spec:   # a member with no spec yet still counts as the epic's own
                loose.append({**member, "level": "story", "dropped": False, "type": None, "type_id": None, "milestones": [], "team": None,
                              "assignee": None, "tasks": None})
                continue
            level = (rows.get(spec) or archived.get(spec) or {}).get("level")
            if level != "feature":
                (releases if level == "release" else loose).append(story(member))
                continue
            comp = self._verb(ctx, "status", spec).get("composition") or {}
            by_label = {str(i["label"]): str(i["spec"]) for i in comp.get("items") or () if i.get("spec") is not None}
            inside = []
            for item in comp.get("items") or ():
                if item.get("spec") is None:
                    continue
                child = str(item["spec"])
                if moved(child, spec, composites, archived):
                    continue
                row = rows.get(child) or {}
                done = item.get("status") == "done"
                inside.append(story({
                    "label": str(item["label"]), "title": str(item.get("title", "")), "spec": child,
                    "stage": item.get("stage"), "done": done, "tasks": None,
                    "after": [by_label[a] for a in map(str, item.get("after") or ()) if a in by_label],
                    "blocked": not done and (item.get("stage") == "blocked" or bool(item.get("waitingOn"))
                                             or bool(row.get("openBlock"))),
                    "lane": "done" if done else "unread" if item.get("status") == "unreadable" else "blocked" if row.get("stage") == "blocked" else row.get("lane", ""),
                    "age_days": age_days(row["date"]) if row.get("date") else None}))
            work = [s for s in inside if s["level"] != "release" and not s["dropped"]]
            features.append({**story(member), "stories": inside,
                             "progress": {"done": sum(1 for s in work if s["done"]), "total": len(work)}})
        return features, loose, releases

    def _dates(self, ctx: PortalContext) -> tuple[dict[str, dict], list[str]]:
        """The schedule's nodes by id and, in words, why there are none (a dependency cycle leaves it without any)."""
        code, payload = self.loan().verb(ctx.root, ["schedule", "--all"], None)
        why = f"dependências em ciclo, {' → '.join('#' + str(i) for i in payload['cycle'])}" if payload.get("cycle") else \
            str(payload.get("message") or payload.get("error") or "o cronograma não respondeu")
        return {str(n["id"]): n for n in payload.get("nodes") or ()}, [f"datas não lidas: {why}"] if code else []

    def _schedule_nodes(self, ctx: PortalContext) -> dict[str, dict]:
        return self._dates(ctx)[0]

    def _detail(self, ctx: PortalContext, features: list[dict], loose: list[dict], nodes: Mapping[str, dict],
                waits: list[dict]) -> None:
        """The dates of each story and feature and, per feature, what the side panel shows: its words, its acceptance
        criteria and which of its stories waits for a person."""
        def span(ids: list[str]) -> tuple[str | None, str | None]:
            days = [str(d)[:10] for i in ids for k in ("start", "target", "end") if (d := (nodes.get(i) or {}).get(k))]
            return (min(days), max(days)) if days else (None, None)

        for story in loose:
            story["start"], story["end"] = span([story["spec"]])
        for feature in features:
            own = [feature["spec"], *(s["spec"] for s in feature["stories"])]
            feature["start"], feature["end"] = span(own)
            texts = self._texts(ctx, self._verb(ctx, "status", feature["spec"]))
            feature["about"] = texts.get("Proposal") or texts.get("Problem") or ""
            checks = [_CHECK.match(line) for line in texts.get("Validation", "").splitlines()]
            feature["criteria"] = [{"done": (m.group(1) or "").lower() == "x", "text": m.group(2)}
                                   for m in checks if m]
            feature["criteria_text"] = "" if feature["criteria"] else texts.get("Validation", "")
            feature["waiting"] = [w for w in waits if w["spec"] in own]

    @staticmethod
    def _ties(members: list[dict], features: list[dict], others: list[dict], nodes: Mapping[str, dict]) -> None:
        """What each member depends on and what it frees, written on it as `depends_on` and `frees`: the `after` of the
        epic and of its features, and the dependencies of the schedule. A feature answers for its stories, and a story
        of another feature is named by that feature. A member with no spec yet is known by its label."""
        key = {m["label"]: m["spec"] or m["label"] for m in members}
        titles = {**{key[m["label"]]: m["title"] for m in members}, **{i: str(n.get("title") or "") for i, n in nodes.items()}}
        needs = {i: {str(d) for d in n.get("dependsOn") or ()} for i, n in nodes.items()}
        for m in members:
            needs.setdefault(key[m["label"]], set()).update(key[a] for a in m["after"] if a in key)
        for story in (s for f in features for s in f["stories"]):
            needs.setdefault(story["spec"], set()).update(story.pop("after"))
        frees: dict[str, set[str]] = {}
        for one, found in needs.items():
            for other in found:
                frees.setdefault(other, set()).add(one)
        specs = {m["spec"] for m in members} | set(nodes)

        def named(ids: set[str]) -> list[dict[str, str]]:
            return [{"id": i if i in specs else "", "title": titles.get(i) or f"#{i}"} for i in sorted(ids)]

        for m in (*others, *(s for f in features for s in f["stories"])):
            one = m["spec"] or m["label"]
            m["depends_on"], m["frees"] = named(needs.get(one, set())), named(frees.get(one, set()))
        owner = {s["spec"]: f["spec"] for f in features for s in f["stories"]}
        for feature in features:
            own = {feature["spec"], *(s["spec"] for s in feature["stories"])}
            for name, ties in (("depends_on", needs), ("frees", frees)):
                feature[name] = named({owner.get(d, d) for i in own for d in ties.get(i, ()) if d not in own})

    def _epic_teams(self, ctx: PortalContext, lead: object, features: list[dict], loose: list[dict],
                    releases: list[dict], rows: Mapping[str, dict], nodes: Mapping[str, dict]) -> list[dict]:
        """The epic's stories per team, with who is on them; a person in more than `WEEK_LIMIT` epics this week is
        named (the same count the Gantt's load draws)."""
        config = self._verb(ctx, "config")
        names, people = marcos.team_names(config), marcos.people_names(config)
        composites = self._composites(ctx) or {}
        monday = date.fromisoformat(today()) - timedelta(days=date.fromisoformat(today()).weekday())
        first, last = monday.isoformat(), (monday + timedelta(days=6)).isoformat()

        def epics_of(spec: str) -> set[str]:
            listed = composites.get(spec) or []
            found = {str(c["epic"]) for c in listed if c["level"] == "epic"}
            for c in listed:
                if c["level"] == "feature":
                    found |= {str(x["epic"]) for x in composites.get(str(c["epic"])) or () if x["level"] == "epic"}
            return found

        week: dict[str, set[str]] = {}
        for spec, row in rows.items():
            who, node = person_of(row), nodes.get(spec) or {}
            days = [str(d)[:10] for k in ("start", "target", "end") if (d := node.get(k))]
            if who and days and min(days) <= last and max(days) >= first:
                week.setdefault(who, set()).update(epics_of(spec))
        busy = {people.get(p, p): len(found) for p, found in week.items() if len(found) > WEEK_LIMIT}
        every = [s for s in (*(s for f in features for s in f["stories"]), *loose, *releases) if not s["dropped"]]
        stories = [s for s in every if s["level"] != "release"]
        shipped = [s for s in every if s["level"] == "release"]
        lead_name = names.get(str(lead), str(lead)) if lead else None
        found = []
        for team in sorted({s["team"] for s in every if s.get("team")}, key=lambda n: (n != lead_name, n)):
            own = [s for s in stories if s.get("team") == team]
            out = {s["spec"]: s for s in shipped if s.get("team") == team}
            who = sorted({s["assignee"] for s in (*own, *out.values()) if s.get("assignee")})
            found.append({"name": team, "lead": team == lead_name, "total": len(own), "releases": len(out),
                          "done": sum(1 for s in own if s["done"]), "people": who,
                          "busy": [{"name": p, "epics": busy[p], "limit": WEEK_LIMIT} for p in who if p in busy]})
        return found

    def _texts(self, ctx: PortalContext, status: Mapping[str, Any]) -> dict[str, str]:
        """The epic's own words the screen quotes: the sections it filled among the three it reads."""
        filled = [s["heading"] for s in status.get("sections") or ()
                  if s["state"] == "filled" and s["heading"] in ("Problem", "Proposal", "Validation")]
        if not filled:
            return {}
        shown = self._verb(ctx, "section", str(status["id"]), ",".join(filled))
        return {s["heading"]: str(s.get("body") or "").strip() for s in shown.get("sections") or ()}

    def decide(self, ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
        """What waits for a person, each with the actions it allows, and `waiting`'s groups: who it waits for and
        the attention it asks, as the verb answers them."""
        found = self._verb(ctx, "waiting", "--versions")
        rights = self._rights(ctx)
        approval = ["approve", "note"] if rights["can_approve"] else ["note"]
        items = [{**w, "where": _where(w)[0], "href": _where(w)[1],
                  "actions": approval if w["kind"] == "approval" else ["note"] if w.get("spec") or w.get("note") else []}
                 for w in self._waiting(ctx, found)]
        groups = [{**{k: g[k] for k in ("person", "name", "specs", "minutes", "noBasis")},
                   "ids": [_wait(i)["id"] for i in g["items"]]} for g in found["groups"]]
        return {"items": items, "groups": groups, "people": found["people"], "cli": f"{CQ} waiting --json",
                **rights}

    def effort(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """One spec's effort as `cq specs effort` answers it, asked after the screen is up. The history's replay
        (`backtest`) stays in the verb."""
        spec_id = spec_ref(query.get("id"))
        got = self._verb(ctx, "effort", spec_id)
        agent = {k: v for k, v in got["effort"]["agent"].items() if k != "backtest"}
        return {"id": spec_id, "effort": {**got["effort"], "agent": agent}, "concluded": got["concluded"],
                "version": effort_version(got["effort"]),
                "bands": got["bands"], "agent_run": bool(self.loan().agent_run()), "names": marcos.people_names(self._verb(ctx, "config")),
                "cli": f"{CQ} effort {spec_id} --json", **self._rights(ctx)}

    def effort_epic(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """The totals of an epic's stories, the ones `status --epic <id> --effort` answers."""
        epic_id = spec_ref(query.get("id"))
        got = self._verb(ctx, "status", "--epic", epic_id, "--effort")
        return {"effort": got.get("effort"), "cli": f"{CQ} status --epic {epic_id} --effort --json"}

    # ── writes ───────────────────────────────────────────────────────────────────────────
    def writes(self):
        """Each write names its action of the role policy (`specs/roles.py` `PORTAL_ACTIONS`)."""
        return {"rank": Action(self.rank, action="prioritize"),
                "capture": Action(self.capture, action="capture"),
                "note": Action(self.note, action="capture"),
                "approve": Action(self.approve, action="approve"),
                "child-new": Action(self.child_new, action="capture", also=("plan",)),
                "milestone-link": Action(self.milestone_link, action="plan"),
                "effort": Action(self.fix_effort, action="assign")}

    def milestone_link(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        self._writable(ctx)
        ident = marcos.milestone_id(body.get("milestone"))
        spec_id = spec_ref(body.get("spec"), "spec")
        self._verb(ctx, "milestone", spec_id, "--add", ident)
        return {"spec": spec_id, "milestone": ident}

    def fix_effort(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Fix the agent's minutes and the attention bands of `spec`, with the reason the verb records."""
        self._writable(ctx)
        spec_id = spec_ref(body.get("spec"), "spec")
        why = " ".join(_text(body, "why", MAX_TEXT).split())
        flags = []
        for name in ("agent", "decide", "review", "act"):
            value = "" if body.get(name) is None else str(body[name]).strip()
            if value and not re.fullmatch(r"[0-9]{1,9}", value):
                raise Refused(422, "sp-portal-bad-input", f"`{name}` são minutos inteiros")
            if value:
                flags.append(f"--{name}={value}")
        if not flags:
            raise Refused(422, "sp-portal-bad-input", "informe ao menos um valor para fixar")
        version = body.get("version")
        if version is None:
            raise Refused(409, "sp-effort-version-missing", "esta tela não informa o esforço que mostrou, e nada "
                          "foi gravado: recarregue a página, confira o valor e fixe de novo")
        if not isinstance(version, str):
            raise Refused(422, "sp-portal-bad-input", "`version` é o texto que a leitura do esforço respondeu")
        code, payload = self._write_over_read(ctx, ["effort", spec_id, *flags, f"--why={why}",
                                                    f"--expect={version}"])
        if payload.get("code") == "sp-effort-changed":
            raise Refused(409, "sp-effort-changed", f"o esforço da #{spec_id} mudou depois que esta tela o leu, e "
                          "nada foi gravado: feche, confira o valor atual e fixe de novo")
        if payload.get("code") == "sp-effort-pinned":
            raise Refused(422, "sp-effort-pinned",
                          f"fixado por uma pessoa ({payload.get('by')}, {payload.get('date')}): {payload.get('why')}. "
                          "Este portal roda dentro de um agente, que não substitui esse valor.")
        if code != 0 or payload.get("ok") is False:
            self._refuse(payload)
        return {"spec": spec_id}

    def _write_over_read(self, ctx: PortalContext, argv: list[str]) -> tuple[int, dict]:
        """A verb that compares what a screen showed with what is stored: fetch first, so another clone's change
        is seen, and send again when another process wrote the document between its read and its write."""
        self._fetch(ctx)
        return self._retried(ctx, argv)

    def _fetch(self, ctx: PortalContext) -> None:
        try:
            self.loan().fetch(ctx.root)
        except Exception as refused:  # noqa: BLE001 — a store refusal carries its payload in `err`
            if not (payload := getattr(refused, "err", None)):
                raise
            raise Refused(409, str(payload.get("code")), "o remoto do store não respondeu, e sem ele não dá para "
                          "conferir o que mudou: nada foi gravado") from None

    def _retried(self, ctx: PortalContext, argv: list[str]) -> tuple[int, dict]:
        for _ in range(ATTEMPTS):
            code, payload = self.loan().verb(ctx.root, argv)
            if payload.get("code") != "sp-git-stale-write":
                break
        return code, payload

    @staticmethod
    def _writable(ctx: PortalContext) -> None:
        if ctx.read_only:
            raise Refused(403, "sp-read-only", "as escritas estão desligadas neste portal")

    def rank(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Move `spec` before or after another, refusing with 409 when the board moved since `version`."""
        self._writable(ctx)
        spec_id = spec_ref(body.get("spec"), "spec")
        before, after = body.get("before"), body.get("after")
        if (before is None) == (after is None):
            raise Refused(422, "sp-portal-bad-input", "dê exatamente um de `before` ou `after`")
        anchor = spec_ref(before if before is not None else after, "before" if before is not None else "after")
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
                          f"a #{spec_id} não pode ir para lá: {_ahead(_group(rows[spec_id]), _group(rows[anchor]))} "
                          "ordena antes do rank")
        dates = {s["id"]: str(s.get("date") or "") for s in self._open(ctx)}
        mates = [i for i, group in zip(order, groups) if group == _group(rows[spec_id])]
        keys = [(_level(rows[i].get("priority")), dates.get(i, ""), i) for i in mates]
        changed = []
        for position, level in _relevel(keys, mates.index(spec_id)).items():
            self._verb(ctx, "record", mates[position], "priority", f"--set=level={level}")
            changed.append(mates[position])
        return {"spec": spec_id, "order": order, "changed": changed}

    def capture(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Create a spec holding only its title and problem, in one write: it is born with its text or not at all."""
        self._writable(ctx)
        argv, stdin = self._new_spec(ctx, body)
        with self._naming_leak(ctx, body, (("title", "Título"), ("problem", "Problema"))):
            return {"spec": str(self._verb(ctx, *argv, stdin=stdin)["id"])}

    @staticmethod
    @contextmanager
    def _naming_leak(ctx: PortalContext, body: Mapping[str, Any], fields):
        """A leak refusal that wrote nothing, said with the form's field and the kind of content, never the
        content: the same guard, run over each of `fields` (`(name in the body, label on the screen)`)."""
        try:
            yield
        except Refused as error:
            if error.code != "sp-leak" or error.extra.get("created"):
                raise
            for name, word in fields:
                _, found = guard_text(str(body.get(name) or ""), ctx.root)
                if found:
                    label = found[0].label
                    kind = "um termo da lista privada" if label.startswith("denylist:") else f"conteúdo do tipo `{label}`"
                    raise Refused(422, "sp-leak", f"o campo {word} traz {kind}, que o store não grava: remova e "
                                  "envie de novo; nada foi gravado") from None
            raise

    def _new_spec(self, ctx: PortalContext, body: Mapping[str, Any]) -> tuple[list[str], str]:
        """The `new` call of a capture. The problem keeps its indentation (an indented first line is a code block),
        only the blank lines around it go. A `subject` must be one the store declares; without one the verb takes the
        declared default, or refuses."""
        text_fields(body, "title", "problem", "subject", "level")
        title = " ".join(_text(body, "title", MAX_TITLE).split())
        _text(body, "problem", MAX_TEXT)
        problem = str(body["problem"]).strip("\r\n").rstrip()
        check = getattr(self.loan(), "nested_heading", None)
        if check is not None and (line := check(problem)):
            raise Refused(422, "sp-write-nested-heading",
                          f"o problema tem a linha `{line.strip()}`, que abriria outra seção: use `###` ou tire os `#`")
        notice = getattr(self.loan(), "omitted_line", None)
        if notice is not None and (line := notice(problem)):
            raise Refused(422, "sp-write-omitted-notice",
                          f"o problema tem a linha `{line}`, o aviso de uma leitura cortada: cole o texto inteiro")
        flags = [f"--title={title}"]
        subject = str(body.get("subject") or "").strip()
        if subject:
            if subject not in {s["id"] for s in self._subjects(ctx)[0]}:
                raise Refused(422, "sp-portal-bad-input", f"o assunto `{subject}` não está declarado no store")
            flags.append(f"--subject={subject}")
        else:
            subjects, default = self._subjects(ctx)
            if subjects and not default:
                raise Refused(422, "sp-no-subject", "escolha um assunto: o store declara assuntos e nenhum é o padrão")
        if body.get("level") == "epic":
            flags.append("--level=epic")
        return ["new", _slug(title), *flags], f"## Problem\n\n{problem}\n"

    def child_new(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """A new story, or a new feature, listed by `parent`. A feature is a spec that lists members, so it is born
        with its first story (`story`). Linking is planning: the `plan` role is checked before anything is created,
        and both specs of a feature pass the checks of `new` before the first one is."""
        self._writable(ctx)
        guard = getattr(self.loan(), "guard", None)
        if guard is not None:
            _warning, refusal = guard("plan", ctx.root)
            if refusal:
                raise Refused(403, str(refusal.get("code") or "sp-role-forbidden"), str(refusal.get("message") or ""))
        text_fields(body, "kind", "title", "story", "problem", "subject")
        parent = spec_ref(body.get("parent"), "parent")
        feature = body.get("kind") == "feature"
        first = " ".join(_text(body, "story", MAX_TITLE).split()) if feature else ""
        self._verb(ctx, "status", parent)
        fields = {k: body.get(k) for k in ("title", "problem", "subject")}
        calls = [self._new_spec(ctx, fields)]
        words = [("title", "Título"), ("problem", "Problema")]
        if feature:
            calls.append(self._new_spec(ctx, {**fields, "title": first}))
            words.insert(1, ("story", "Primeira story"))
            with self._naming_leak(ctx, body, words):
                for argv, stdin in calls:
                    self._verb(ctx, *argv, "--check", stdin=stdin)
        made, listed, written = [], False, []
        try:
            for argv, stdin in calls:
                with self._naming_leak(ctx, body, () if made else words):
                    made.append(str(self._verb(ctx, *argv, stdin=stdin)["id"]))
                written.append(f"a #{made[-1]}")
            if feature:
                self._verb(ctx, "link", "add", made[0], made[1])
                listed = True
                written.append(f"a #{made[1]} listada na #{made[0]}")
            self._verb(ctx, "link", "add", parent, made[0])
        except Refused as error:
            if not made:
                raise
            left = f"a #{made[0]} não foi ligada à #{parent}"
            if feature and len(made) == 2 and not listed:
                left = f"a #{made[1]} não foi listada na #{made[0]}, e {left}"
            failed = unfinished(error, f"{', '.join(written)}; {left}")
            failed.extra = {**failed.extra, "created": made}
            raise failed from None
        return {"spec": made[0]}

    def note(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Append one discovery line to `spec`."""
        self._writable(ctx)
        text_fields(body, "text")
        spec_id = spec_ref(body.get("spec"), "spec")
        text = " ".join(_text(body, "text", MAX_TEXT).split())
        self._verb(ctx, "discover", spec_id, "--", text)
        return {"spec": spec_id}

    def approve(self, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
        """Stamp the human approval of `spec`, only over the title and sections of `version`, the one the
        screen read; a spec that is not ready refuses."""
        self._writable(ctx)
        spec_id = spec_ref(body.get("spec"), "spec")
        if self._agent_run():
            raise Refused(403, "sp-portal-agent-approve", self._approve_how(spec_id))
        version = body.get("version")
        if version is None:
            raise Refused(409, "sp-approve-version-missing", "esta tela não informa o texto que mostrou, e nada foi "
                          "aprovado: recarregue a página, leia a spec e aprove de novo")
        if not is_approval_version(version):
            raise Refused(422, "sp-portal-bad-input", "`version` é o objeto que a leitura da spec respondeu")
        code, payload = self._write_over_read(ctx, ["record", spec_id, "approved", f"--set=date={today()}",
                                                    "--set=by=human", f"--expect={json.dumps(version)}"])
        if payload.get("code") == "sp-approve-changed":
            changed = [CHANGED.get(c, c) for c in payload["changed"]]
            raise Refused(409, "sp-approve-changed", f"a #{spec_id} mudou depois que a tela a leu "
                          f"({', '.join(changed)}), e nada foi aprovado. Leia o texto atual e aprove de novo.",
                          {"changed": payload["changed"]})
        if payload.get("code") == "sp-record-write-once":
            held = payload.get("current") if isinstance(payload.get("current"), dict) else {}
            who = {"human": "uma pessoa", "orchestrator-forced": "o orquestrador"}.get(held.get("by"), held.get("by"))
            said = (f" por {who}" if who else "") + (f" em {held['date']}" if held.get("date") else "")
            raise Refused(409, "sp-record-write-once", f"a #{spec_id} já está aprovada{said}; nada foi gravado")
        if payload.get("code") == "sp-approve-not-ready":
            raise Refused(422, "sp-portal-not-ready",
                          "a spec não está pronta; faltam: " + (", ".join(payload.get("missing") or ()) or "?"))
        if code != 0 or payload.get("ok") is False:
            self._refuse(payload)
        return {"spec": spec_id}


PANEL = Tarefas()

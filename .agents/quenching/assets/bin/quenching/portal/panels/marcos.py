"""The milestones as the portal's screens read them, over `cq specs milestones` and `forecast`.

The scope of a milestone has one computation (`specs/milestone_scope.py`), which `cq specs milestones <id>`
answers; every screen that counts what is missing (Marcos, Gantt, board, portfolio, spec) reads that verb and counts
nothing on its own. The forecast is `cq specs forecast --milestone`; a store with too little history answers no date
and no chance, and no screen then invents one. No panel of its own: the `portfolio` and `tarefas` panels use it.
Every function takes the panel's `verb` (`verb(ctx, *argv)`)."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from quenching.common.output import shell_line
from quenching.portal.panel import PortalContext, Refused

Verb = Callable[..., dict]

#: The words of a milestone's situation, with the tone of the seal.
SITUATION = {"delivered": ("Entregue", "ok"), "late": ("Atrasado", "critical"),
             "risk": ("Em risco", "attention"), "on-time": ("No prazo", "ok")}
#: A forecast is asked with one seed, so two screens never disagree.
SEED = "1"
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# The ids the CLI accepts (`specs/elements.py` `ID_RE`).
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,114}$")
#: The fields of a milestone's history in the screen's words.
_FIELD = {"due": "Data", "name": "Nome", "motive": "Motivo", "text": "Texto", "order": "Ordem", "owner": "Dono",
          "delivered": "Entregue em", "doneWhen": "Pronto quando", "history": "Histórico"}


def effort_totals(verb: Verb, ctx: PortalContext, ident: object) -> dict[str, Any]:
    """The effort totals `cq specs milestones <id>` answers, asked apart from the screen."""
    wanted = element_id(ident)
    try:
        found = verb(ctx, "milestones", wanted)
    except Refused as error:
        if error.code == "sp-unknown-milestone":
            raise Refused(404, error.code, f"não há marco `{wanted}`") from None
        raise
    return {"effort": found.get("effort"), "cli": shell_line(["cq", "specs", "milestones", wanted, "--json"])}


def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def people_names(config: Mapping[str, Any]) -> dict[str, str]:
    return {str(p["id"]): str(p.get("name") or p["id"]) for p in config.get("people") or ()}


def team_names(config: Mapping[str, Any]) -> dict[str, str]:
    return {str(t["id"]): str(t.get("name") or t["id"]) for t in config.get("teams") or ()}


#: The words of the types a store usually declares without a `name`.
_TYPE_WORDS = {"defect": "Bug", "bug": "Bug", "chore": "Manutenção", "spike": "Investigação", "hotfix": "Hotfix",
               "epic": "Épico", "spec": "Spec"}


def type_word(kind: str) -> str:
    """A readable word for a type key the store declares no `name` for."""
    return _TYPE_WORDS.get(kind) or kind.replace("-", " ").capitalize()


def type_label(labels: Mapping[str, str], kind: object) -> str | None:
    return (labels.get(str(kind)) or type_word(str(kind))) if kind else None


def type_names(config: Mapping[str, Any]) -> dict[str, str]:
    """`{key: label}` of the types the store declares: the entry's `name`, else a readable word for the key."""
    return {key: str(value.get("name") or type_word(key))
            for key, value in (config.get("workItemTypes") or {}).items()}


def forecast(verb: Verb, ctx: PortalContext, ident: str) -> dict[str, Any] | None:
    """`{date, chance}` of the milestone at 85%, or None when the store cannot forecast it."""
    try:
        block = verb(ctx, "forecast", "--milestone", ident, "--seed", SEED).get("forecast") or {}
    except Refused:
        return None
    if block.get("status") != "ok":
        return None
    chance = block.get("probabilityByDue")
    return {"date": str(block["percentiles"]["85"]["date"]), "risk": block.get("risk"),
            "chance": None if chance is None else round(float(chance) * 100)}


def situation(meta: Mapping[str, Any], totals: Mapping[str, int], seen: Mapping[str, Any] | None) -> str | None:
    """`delivered`, `late`, `risk`, `on-time`, or None when nothing tells: no story, or no history."""
    if meta.get("delivered") or (totals["total"] and not totals["remaining"]):
        return "delivered"
    if not totals["remaining"]:
        return None
    due = meta.get("due")
    if due and str(due) < today():
        return "late"
    if totals["blocked"] or (seen and seen.get("risk") not in (None, "on-track")):
        return "risk"
    return "on-time" if seen and seen.get("risk") == "on-track" else None


class Milestones:
    """Every declared milestone with its scope, read once per request."""

    def __init__(self, verb: Verb, ctx: PortalContext, config: Mapping[str, Any]) -> None:
        self.people = people_names(config)
        declared = verb(ctx, "milestones").get("milestones") or []
        self.list: list[dict[str, Any]] = []
        self.by_spec: dict[str, list[str]] = {}
        for meta in declared:
            ident = str(meta["id"])
            view = verb(ctx, "milestones", ident)
            totals = {k: int((view.get("totals") or {}).get(k, 0)) for k in ("total", "done", "remaining", "blocked")}
            open_due = not meta.get("delivered") and totals["remaining"] and meta.get("due")
            seen = forecast(verb, ctx, ident) if open_due else None
            word = situation(meta, totals, seen)
            rows = {str(r["id"]): r for r in view.get("specs") or ()}
            self.list.append({
                "id": ident, "name": str(meta.get("name") or ident), "due": meta.get("due") or None,
                "delivered": meta.get("delivered") or None, "totals": totals, "forecast": seen,
                "situation": None if word is None else {"key": word, "word": SITUATION[word][0],
                                                        "tone": SITUATION[word][1]},
                "owner": self.people.get(str(meta.get("owner")), meta.get("owner")) if meta.get("owner") else None,
                "done_when": list(meta.get("doneWhen") or ()), "rows": rows,
                "order": meta.get("order"), "motive": meta.get("motive") or None, "text": meta.get("text") or None,
                "history": list(meta.get("history") or ()), "impediments": list(view.get("impediments") or ()),
            })
            for spec in rows:
                self.by_spec.setdefault(spec, []).append(ident)
        self.list.sort(key=lambda m: (m["due"] is None, m["due"] or "", m["id"]))
        self.index = {m["id"]: m for m in self.list}
        for held in self.by_spec.values():
            held.sort(key=lambda i: (self.index[i]["due"] is None, self.index[i]["due"] or "", i))

    def chip(self, ident: str) -> dict[str, Any]:
        m = self.index[ident]
        return {"id": ident, "name": m["name"], "due": m["due"]}

    def of(self, spec: str) -> list[dict[str, Any]]:
        """The milestones the spec serves, the nearest date first."""
        return [self.chip(i) for i in self.by_spec.get(spec, ())]

    def next_of(self, specs: list[str]) -> dict[str, Any] | None:
        """The nearest open milestone any of `specs` serves, with how many more there are."""
        found = {i for s in specs for i in self.by_spec.get(s, ())}
        open_ones = [m for m in self.list if m["id"] in found and not m["delivered"]]
        return {**self.chip(open_ones[0]["id"]), "more": len(open_ones) - 1} if open_ones else None

    def current(self, wanted: str) -> dict[str, Any] | None:
        """The one asked for, else the first still open with a date from today on, else the first."""
        if wanted:
            if wanted not in self.index:
                raise Refused(404, "sp-unknown-milestone", f"não há marco `{wanted}`")
            return self.index[wanted]
        ahead = [m for m in self.list if not m["delivered"] and m["totals"]["remaining"]]
        return next((m for m in ahead if (m["due"] or "") >= today()), ahead[0] if ahead else
                    (self.list[0] if self.list else None))


def queue_key(m: Mapping[str, Any]) -> tuple:
    """The leadership's order, as the ranking reads it: the ordered ones first, then by date and id."""
    return (0 if m.get("order") else 1, m.get("order") or 0, m.get("due") or "9999-12-31", m["id"])


def order_version(milestones: list[Mapping[str, Any]]) -> str:
    """A short hash of each milestone's place: what an order write must still find."""
    pairs = sorted((str(m["id"]), int(m.get("order") or 0)) for m in milestones)
    return hashlib.sha256(repr(pairs).encode()).hexdigest()[:16]


def orderable(m: Mapping[str, Any]) -> bool:
    return not m.get("delivered") and bool(_ID.match(m["id"]))


def _said(value: object) -> str:
    """A history value as one short line: a list as its count, nothing as a dash."""
    if value is None or value == "":
        return "—"
    if isinstance(value, list):
        return f"{len(value)} itens" if len(value) != 1 else "1 item"
    return " ".join(str(value).split())


def history(m: Mapping[str, Any], people: Mapping[str, str]) -> list[dict[str, Any]]:
    """The changes of one milestone, newest first: what, from and to, who and why."""
    rows = [{"at": str(row.get("at") or ""), "who": people.get(str(row.get("actor")), row.get("actor")),
             "agent": bool(row.get("agent")), "field": str(row.get("field") or ""),
             "label": _FIELD.get(str(row.get("field") or "").split(".")[0], str(row.get("field") or "")),
             "from": _said(row.get("from")), "to": _said(row.get("to")), "why": row.get("why") or None}
            for row in m.get("history") or () if isinstance(row, Mapping)]
    return rows[::-1]


def impediments(m: Mapping[str, Any]) -> list[dict[str, Any]]:
    """What holds the milestone back, as `cq specs milestones <id>` answers it."""
    return [{"spec": str(r["id"]), "title": str(r.get("title") or ""), "why": r.get("why"),
             "waiting": [str(w) for w in r.get("waiting") or ()]} for r in m.get("impediments") or ()]


def card(m: Mapping[str, Any]) -> dict[str, Any]:
    return {k: m[k] for k in ("id", "name", "due", "situation", "totals")}


def why(row: Mapping[str, Any]) -> str:
    """Why a story is in the milestone, in words, from the scope's `via` and `because`."""
    via = row.get("via")
    if via == "feature":
        return "Pela feature"
    if via == "epic":
        return "Pelo épico"
    if via == "dependency":
        return f"Dependência: {row.get('because')} precisa dela"
    return "Ligada direto"


def shared(milestones: Milestones, ident: str) -> list[dict[str, Any]]:
    """The open stories of `ident` that also serve another open milestone, with the one whose date holds."""
    here = milestones.index[ident]
    found = []
    for spec, row in here["rows"].items():
        others = [milestones.index[i] for i in milestones.by_spec.get(spec, ())
                  if i != ident and not milestones.index[i]["delivered"]]
        if not others or not row.get("story") or row.get("done"):
            continue
        first = others[0]
        mine = here["due"] is not None and (first["due"] is None or here["due"] <= first["due"])
        found.append({"spec": spec, "title": str(row.get("title") or ""),
                      "others": [milestones.chip(m["id"]) for m in others],
                      "holds": "Vale o prazo deste marco, que vem antes." if mine else
                               "Vale o prazo do outro, que vem antes."})
    return found


def ready_command(rows: list[Mapping[str, Any]]) -> str:
    """The command that runs what is ready among `rows` (`{id, stage, blocked, done}`): shown to copy, the
    portal starts no process."""
    ready = [str(r["id"]) for r in rows
             if r.get("stage") in ("ready", "approved", "executing") and not r.get("blocked") and not r.get("done")]
    return f"/quenching-specs orchestrate {' '.join(ready)}" if ready else ""


def _value(body: Mapping[str, Any], name: str) -> str:
    value = body.get(name)
    text = " ".join(value.split()) if isinstance(value, str) else ""
    if not text:
        raise Refused(422, "sp-portal-bad-input", f"`{name}` é obrigatório")
    if len(text) > 200:
        raise Refused(422, "sp-portal-bad-input", f"`{name}` passa de 200 caracteres")
    return text


def _due(body: Mapping[str, Any]) -> str:
    text = _value(body, "due")
    if not _DAY.match(text):
        raise Refused(422, "sp-portal-bad-input", "`due` é uma data AAAA-MM-DD")
    return text


def element_id(value: object) -> str:
    """`value` as the id of a store element, else a 404: an address that names none."""
    text = str(value or "")
    if not _ID.match(text):
        raise Refused(404, "sp-unknown-project", "id inválido")
    return text


def milestone_id(value: object) -> str:
    text = str(value or "").strip()
    if not _ID.match(text):
        raise Refused(422, "sp-portal-bad-input", "id de marco inválido")
    return text


def slug(name: str) -> str:
    plain = unicodedata.normalize("NFD", name.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:60]


def create(verb: Verb, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
    """Declare a new milestone from its name and date; a name already declared refuses."""
    name, due = _value(body, "name"), _due(body)
    ident = milestone_id(slug(name))
    if any(str(m["id"]) == ident for m in verb(ctx, "milestones").get("milestones") or ()):
        raise Refused(422, "sp-portal-bad-input", f"já existe o marco `{ident}`")
    verb(ctx, "milestone-set", ident, f"--name={name}", f"--due={due}")
    return {"milestone": ident}


def _unmoved(verb: Verb, ctx: PortalContext, argv: tuple[str, ...], code: str, message: str) -> None:
    """Run a write that names what it expects to find; the store saying otherwise is the 409 `code`."""
    try:
        verb(ctx, *argv)
    except Refused as refused:
        if refused.code != "sp-milestone-changed":
            raise
        raise Refused(409, code, message) from refused


_ORDER_CHANGED = "a ordem dos marcos mudou desde que você a carregou; ela foi recarregada, tente de novo"
_DATE_CHANGED = "a data deste marco mudou desde que você a carregou; feche, confira a data nova e mude de novo"


def move(verb: Verb, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
    """Move the date of a milestone; the reason goes to its history. `was` is the date the screen showed: a date
    that is no longer that one refuses with 409."""
    ident, due, why = milestone_id(body.get("milestone")), _due(body), _value(body, "why")
    was = body.get("was")
    if not isinstance(was, str) or (was and not _DAY.match(was)):
        raise Refused(422, "sp-portal-bad-input", "`was` é a data que a tela mostrava, ou vazio")
    if not any(str(m["id"]) == ident for m in verb(ctx, "milestones").get("milestones") or ()):
        raise Refused(404, "sp-unknown-milestone", f"não há marco `{ident}`")
    _unmoved(verb, ctx, ("milestone-set", ident, f"--due={due}", f"--why={why}", f"--expect-due={was}"),
             "sp-portal-date-changed", _DATE_CHANGED)
    return {"milestone": ident}


def reorder(verb: Verb, ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
    """Write the leadership's order, `order` first to last, refusing with 409 when the places moved since `version`:
    in this clone's view here, and in the store's newest one inside the write."""
    order = body.get("order")
    if (not isinstance(order, list) or not order or len(order) > 200 or len(set(map(str, order))) != len(order)
            or not all(isinstance(i, str) and _ID.match(i) for i in order)):
        raise Refused(422, "sp-portal-bad-input", "`order` é a lista dos marcos, do primeiro ao último, sem repetir")
    held = verb(ctx, "milestones").get("milestones") or []
    if order_version(held) != body.get("version"):
        raise Refused(409, "sp-portal-order-changed", _ORDER_CHANGED)
    places = ",".join(f"{m['id']}:{m['order']}" for m in held if m.get("order"))
    _unmoved(verb, ctx, ("milestone-order", ",".join(order), f"--expect-order={places}"),
             "sp-portal-order-changed", _ORDER_CHANGED)
    return {"order": order}

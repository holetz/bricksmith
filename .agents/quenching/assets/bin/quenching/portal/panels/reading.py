"""What the Tarefas and Portfólio panels both derive from a verb's answer: the step a spec stands on, the epic it belongs
to, the title of a wave, its age. No panel of its own; every value comes from a `cq specs` payload."""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Callable, Mapping

from quenching.common.dates import today
from quenching.portal.panel import Refused
from quenching.specs.parse.epics import organises_work
from quenching.specs.schema import is_abandoned

#: The steps of the board, in order: each groups derived stages of the store.
LANES = (("triage", "Triagem"), ("design", "Desenho"), ("build", "Execução"), ("review", "Revisão"),
         ("done", "Concluída"))
_LANE = {"captured": "triage", "proposed": "design", "designed": "design", "ready": "design",
         "approved": "build", "executing": "build", "archive": "done"}
#: The words of an epic's health, heaviest first.
HEALTH = ("late", "risk", "unread", "on-time", "undated")
_NUMBER = re.compile(r"^\s*(?:\d+[.)]\s*)?(?:Onda\s+\d+\s*[—–:-]\s*)?", re.IGNORECASE)

_SPEC_REF = re.compile(r"^(?:[0-9]{1,18}|[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}#[0-9]{1,18})$")

Verb = Callable[..., dict]


def spec_ref(value: object, name: str = "id") -> str:
    """A spec id (digits, or `owner/repo#digits`); anything that could read as a CLI option refuses."""
    text = str(value).strip().lstrip("#") if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    if not text:
        raise Refused(422, "sp-portal-bad-input", f"`{name}` is required")
    if not _SPEC_REF.match(text):
        raise Refused(422, "sp-portal-bad-input", f"`{name}` is not a valid spec id")
    return text


def partial(error: Refused, written: str) -> Refused:
    """`error` of a write of several verbs, saying what the earlier ones already recorded: nothing is undone."""
    return Refused(error.status, error.code,
                   f"{error.message} — já gravado: {written}. Confira antes de tentar de novo.", error.extra)


def delivered(row: Mapping[str, Any]) -> bool:
    """Archived as `done` (or with no `outcome`) right now: an abandoned spec is no delivery."""
    return row.get("phase") == "archive" and not abandoned(row)


def abandoned(row: Mapping[str, Any]) -> bool:
    """Archived and not delivered: it leaves every total, of what is done and of what there is to do."""
    return is_abandoned(row.get("phase"), row.get("outcome"))


def home(row: Mapping[str, Any]) -> bool:
    """A live composite that organises work: one a story can move to."""
    return not abandoned(row) and organises_work(row.get("title"))


def moved(spec: str, holder: str, composites: Mapping[str, list[dict]], rows: Mapping[str, dict]) -> bool:
    """`holder` is abandoned and a `home` lists `spec`: it follows that one. `rows` are every spec, by id."""
    return abandoned(rows.get(holder) or {}) and any(
        home(rows.get(str(c["epic"])) or {}) for c in composites.get(spec) or ())


def marked(records: object) -> set[str]:
    """The names of the records a row carries, whichever shape the listing uses (`{name: value}` or
    `["spec:<name>"]`)."""
    if isinstance(records, Mapping):
        return {str(name) for name, value in records.items() if value}
    return {str(r).removeprefix("spec:") for r in records or ()}


def lane(stage: object, records: set[str]) -> str:
    """The step of a spec: its derived stage, and Revisão once a build was reviewed or has its PR."""
    found = _LANE.get(str(stage), "triage")
    return "review" if found == "build" and records & {"reviewed", "pr"} else found


def age_days(day: object) -> int | None:
    """Whole days since `day` (an ISO date), or None when it is not one."""
    try:
        return max(0, (date.fromisoformat(today()) - date.fromisoformat(str(day)[:10])).days)
    except ValueError:
        return None


def wave_title(title: object, number: int) -> str:
    """The wave's own title without the number its heading carries (`2. Onda 2 — Telas` is `Telas`); "Onda N" when
    nothing else is left."""
    name = _NUMBER.sub("", str(title or "")).strip()
    if not name or name.isdigit():
        return f"Onda {number}" if number else "Sem onda"
    return name[0].upper() + name[1:]


def person_of(row: Mapping[str, Any]) -> str | None:
    """The `owner`, else the first of `assignees` (a list or a comma-separated string)."""
    if row.get("owner"):
        return str(row["owner"])
    people = row.get("assignees")
    if isinstance(people, str):
        people = people.split(",")
    found = [str(p).strip() for p in people or () if str(p).strip()]
    return found[0] if found else None


def progress(tasks: object) -> dict[str, int]:
    counts = tasks if isinstance(tasks, Mapping) else {}
    return {"done": int(counts.get("checked") or 0), "total": int(counts.get("total") or 0)}


def lines_unread(count: int) -> str:
    return f"{count} {'linha' if count == 1 else 'linhas'} do épico não {'lida' if count == 1 else 'lidas'}"


def health(items: list[tuple[str, str]], nodes: Mapping[str, dict], due: str | None,
           missed: list[str]) -> dict[str, str]:
    """An epic's health as `{key, reason}`, the same on every screen. `items` are the ids of its members, stories and
    releases with the state of each (`done`, `dropped`, `blocked`, `unread` or any other), `nodes` the schedule's, `due`
    the epic's own date and `missed`, in words, what else could not be read. With nothing late or blocked, a read that
    came back incomplete is `unread`: it could not be judged. What was not read is in the reason under any key."""
    def some(ids: list[str], one: str, many: str) -> str:
        shown = ", ".join(f"#{i}" if i.isdigit() else i for i in ids[:3]) + (f" e mais {len(ids) - 3}" if ids[3:] else "")
        return f"{len(ids)} {one if len(ids) == 1 else many} ({shown})" if ids else ""

    states = {i: state for i, state in items
              if state not in ("done", "dropped") and (nodes.get(i) or {}).get("phase") != "archive"}
    dates = {i: [str(d)[:10] for k in ("target", "end", "start") if (d := (nodes.get(i) or {}).get(k))] for i in states}
    past = [i for i in states if (n := nodes.get(i) or {}) and (day := n.get("target") or n.get("end")) and str(day)[:10] < today()]
    slips = {i: days for i in states if (days := int((nodes.get(i) or {}).get("slipDays") or 0)) > 0}
    worst = max(slips.values(), default=0)
    late = [some(past, "spec com a data vencida", "specs com a data vencida"),
            some(list(slips), *(f"{n} escorregando {'até ' if len(slips) > 1 else ''}{worst} {'dia' if worst == 1 else 'dias'}"
                                for n in ("spec", "specs"))),
            f"o épico venceu em {due[8:10]}.{due[5:7]}.{due[:4]}" if due and states and due < today() else ""]
    stuck = some([i for i, state in states.items() if state == "blocked"], "spec bloqueada", "specs bloqueadas")
    unread = [some([i for i, state in states.items() if state == "unread"], "spec não lida", "specs não lidas"), *missed]
    if any(late) or stuck or any(unread):
        return {"key": "late" if any(late) else "risk" if stuck else "unread",
                "reason": "; ".join(r for r in (*late, stuck, *unread) if r)}
    undated = sum(1 for found in dates.values() if not found)
    if not states:
        reason = "nenhuma spec em aberto"
    elif undated == len(states) and not due:
        reason = "nenhuma spec em aberto tem data"
    else:
        reason = "nada atrasado nem bloqueado" + (f"; {undated} sem data" if undated else "")
    return {"key": "on-time" if due or undated < len(states) else "undated", "reason": reason}


def compositions(verb: Verb, rows: list[dict]) -> tuple[dict[str, dict], list[dict[str, str]]]:
    """`({epic id: composition}, unread)` of the open epics in `rows`: `unread` names each one that could not be
    read, as `{id, title, reason}`."""
    found, unread = {}, []
    for row in rows:
        if row.get("level") != "epic" or row.get("phase", "plans") != "plans":
            continue
        try:
            found[str(row["id"])] = verb("status", "--epic", str(row["id"]))
        except Refused as error:
            unread.append({"id": str(row["id"]), "title": str(row.get("title") or ""), "reason": error.message})
    return found, unread


def membership(comps: Mapping[str, dict], rows: list[dict], unread: list[dict[str, str]] = (),
               composites: Mapping[str, list[dict]] | None = None) -> dict[str, dict[str, Any]]:
    """`{spec id: {id, title, wave}}`: the first open epic that lists the spec. For an `unread` one the store's index
    (`composites`) says which specs it lists, with no wave (0)."""
    titles = {str(r["id"]): str(r.get("title") or "") for r in rows}
    found: dict[str, dict[str, Any]] = {}
    for epic_id, comp in comps.items():
        for item in comp.get("items") or ():
            if item.get("spec") is not None:
                found.setdefault(str(item["spec"]), {"id": epic_id, "title": titles.get(epic_id, ""),
                                                     "wave": int(item.get("group") or 0)})
    missed = {e["id"]: e["title"] for e in unread}
    for spec, listed in (composites or {}).items():
        for epic_id in (str(c["epic"]) for c in listed if str(c["epic"]) in missed):
            found.setdefault(spec, {"id": epic_id, "title": missed[epic_id], "wave": 0})
    return found

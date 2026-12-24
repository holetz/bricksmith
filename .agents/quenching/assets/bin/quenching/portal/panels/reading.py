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


def compositions(verb: Verb, rows: list[dict]) -> dict[str, dict]:
    """`{epic id: composition}` of the open epics in `rows`; an epic that cannot be read is left out."""
    found = {}
    for row in rows:
        if row.get("level") != "epic" or row.get("phase", "plans") != "plans":
            continue
        try:
            found[str(row["id"])] = verb("status", "--epic", str(row["id"]))
        except Refused:
            continue
    return found


def membership(comps: Mapping[str, dict], rows: list[dict]) -> dict[str, dict[str, Any]]:
    """`{spec id: {id, title, wave}}`: the first open epic that lists the spec."""
    titles = {str(r["id"]): str(r.get("title") or "") for r in rows}
    found: dict[str, dict[str, Any]] = {}
    for epic_id, comp in comps.items():
        for item in comp.get("items") or ():
            if item.get("spec") is not None:
                found.setdefault(str(item["spec"]), {"id": epic_id, "title": titles.get(epic_id, ""),
                                                     "wave": int(item.get("group") or 0)})
    return found

"""A project as the portal's screens read it, over `cq specs projects`, `milestones <id>` and `status <epic>`.

The scope of a project and its counts are what `cq specs projects <id>` answers, and those of each of its milestones
what `cq specs milestones <id>` answers; nothing here walks the links or counts stories again. One `projects <id>`
read says which milestones every spec of the project serves. No forecast is asked: a milestone here is only
"Entregue" or "Atrasado", the two words that need none. A date is the schedule's own; a spec with none has none.
No panel of its own: the `portfolio` and `tarefas` panels use it. Every function takes the panel's `verb`
(`verb(ctx, *argv)`)."""
from __future__ import annotations

from typing import Any, Mapping

from quenching.common.output import shell_line
from quenching.portal.panel import PortalContext, Refused
from quenching.portal.panels import marcos
from quenching.portal.panels.reading import lane, marked, person_of, progress


def listing(verb: marcos.Verb, ctx: PortalContext) -> list[dict[str, Any]]:
    """`[{id, name, state}]` of every project; none where the store cannot say."""
    try:
        found = verb(ctx, "projects").get("projects") or []
    except Refused:
        return []
    return [{"id": str(p["id"]), "name": str(p.get("name") or p["id"]), "state": p.get("state")} for p in found]


def _detail(verb: marcos.Verb, ctx: PortalContext, ident: str) -> dict:
    # The id comes from the address: it must be an id, never a flag of the verb.
    wanted = marcos.element_id(ident)
    try:
        return verb(ctx, "projects", wanted)
    except Refused as error:
        if error.code == "sp-unknown-project":
            raise Refused(404, error.code, f"não há projeto `{wanted}`") from None
        raise


def scope(verb: marcos.Verb, ctx: PortalContext, ident: str) -> set[str] | None:
    """The ids of every spec the project reaches, or None when no project is asked for."""
    if not ident:
        return None
    return {str(r["id"]) for r in _detail(verb, ctx, ident).get("specs") or ()}


def step_rows(found: object, people: Mapping[str, str]) -> list[dict[str, Any]]:
    """The human steps a verb answered, with the owner's name and the day each is drawn on: its due, or the day it
    was closed."""
    return [{"id": str(s["id"]), "name": str(s.get("name") or s["id"]), "state": s["state"],
             "owner": people.get(str(s["owner"]), s["owner"]) if s.get("owner") else None,
             "due": s.get("due") or None, "day": s.get("date") or s.get("due") or None,
             "by": people.get(str(s["by"]), s["by"]) if s.get("by") else None,
             "result": s.get("result") or None, "specs": [str(i) for i in s.get("specs") or ()]}
            for s in found or ()]


def step_ids(verb: marcos.Verb, ctx: PortalContext, ident: str) -> set[str]:
    """The human steps of one project, as `cq specs projects <id>` answers them."""
    return {str(s["id"]) for s in _detail(verb, ctx, ident).get("steps") or ()}


def effort_totals(verb: marcos.Verb, ctx: PortalContext, ident: str) -> dict[str, Any]:
    """The effort totals `cq specs projects <id>` answers, asked apart from the screen."""
    found = _detail(verb, ctx, ident)
    return {"effort": found.get("effort"), "cli": shell_line(["cq", "specs", "projects", found["project"]["id"], "--json"])}


def _state(row: Mapping[str, Any], full: Mapping[str, Any]) -> str:
    if row.get("done"):
        return "done"
    if row.get("blocked"):
        return "blocked"
    return "build" if lane(row.get("stage"), marked(full.get("records"))) in ("build", "review") else "design"


def view(verb: marcos.Verb, ctx: PortalContext, ident: str, everything: Mapping[str, Mapping[str, Any]],
         spans: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """One project: its progress, each of its milestones with the stories still missing, the ones in no milestone and
    its epics and features. `everything` is `{id: row}` of the full list, `spans` `{id: {start, end}}` of the schedule."""
    detail = _detail(verb, ctx, ident)
    item = detail["project"]
    config = verb(ctx, "config")
    people, labels = marcos.people_names(config), marcos.type_names(config)

    def spec(row: Mapping[str, Any]) -> dict[str, Any]:
        spec_id = str(row["id"])
        full = everything.get(spec_id) or {}
        kind, who, span = full.get("workItemType"), person_of(full), spans.get(spec_id) or {}
        tasks = row.get("tasks") or {}
        return {"id": spec_id, "title": str(row.get("title") or ""), "type": marcos.type_label(labels, kind),
                "state": _state(row, full), "person": people.get(who, who) if who else None,
                "tasks": progress({"total": tasks.get("total"), "checked": tasks.get("checked")}),
                "start": span.get("start"), "end": span.get("end")}

    rows = detail.get("specs") or []
    missing = [r for r in rows if r.get("story") and not r.get("done")]
    declared = {str(m["id"]): m for m in verb(ctx, "milestones").get("milestones") or ()}
    wanted = {str(i) for i in item.get("milestones") or ()}
    wanted |= {str(i) for r in rows for i in r.get("otherMilestones") or ()}
    found = []
    for name in sorted(wanted & set(declared), key=lambda i: (declared[i].get("due") or "9999-12-31", i)):
        meta = declared[name]
        totals = verb(ctx, "milestones", name).get("totals") or {}
        totals = {k: int(totals.get(k, 0)) for k in ("total", "done", "remaining", "blocked")}
        word = marcos.situation(meta, totals, None)
        own = [spec(r) for r in missing if name in (r.get("otherMilestones") or ())]
        # A delivered milestone is in no `otherMilestones`: nothing of it is missing here.
        found.append({
            "id": name, "name": str(meta.get("name") or name), "due": meta.get("due") or None,
            "delivered": meta.get("delivered") or None, "totals": totals, "specs": own,
            "outside": 0 if meta.get("delivered") else max(totals["remaining"] - len(own), 0),
            "situation": {"key": word, "word": marcos.SITUATION[word][0], "tone": marcos.SITUATION[word][1]}
            if word in ("delivered", "late") else None,
        })
    shown = {m["id"] for m in found}
    loose = [spec(r) for r in missing if not shown.intersection(r.get("otherMilestones") or ())]
    composites = []
    for row in rows:
        spec_id = str(row["id"])
        full = everything.get(spec_id) or {}
        if row.get("story") or full.get("level") not in ("epic", "feature"):
            continue
        counts = (verb(ctx, "status", spec_id).get("composition") or {}).get("progress") or {}
        composites.append({**spec(row), "level": full["level"],
                           "progress": {k: int(counts.get(k, 0)) for k in ("done", "total")}})
    composites.sort(key=lambda c: (c["level"] != "epic", c["title"]))
    owner = item.get("owner")
    totals = detail.get("totals") or {}
    return {
        "id": str(item["id"]), "name": str(item.get("name") or item["id"]), "goal": item.get("goal") or None,
        "owner": people.get(str(owner), owner) if owner else None, "state": item.get("state") or "active",
        "totals": {k: int(totals.get(k, 0)) for k in ("total", "done", "remaining", "blocked")},
        "milestones": found, "loose": loose, "composites": composites,
        "steps": step_rows(detail.get("steps"), people),
        "unresolved": [str(i) for i in detail.get("unresolved") or ()],
        "foreign": [str(i) for i in detail.get("foreign") or ()],
        "cli": shell_line(["cq", "specs", "projects", item["id"], "--json"]),
    }

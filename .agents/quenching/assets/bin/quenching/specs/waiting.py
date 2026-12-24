"""What waits for each person: one rule for `cq specs waiting` and the portal (spec 2802).

Five things wait: a human step nobody has closed (`step`, for its owner), a spec ready and not approved (`approval`), a blocked task, an open block or a task line nothing
reads (`blocked`), and a `question` or `decision` note no person has replied to — what closes one is
`notes.open_ids`, not a rule of this module. An approval waits for who holds a role that approves;
everything else for the spec's owner, else every assignee (a milestone's owner for a note on it).

A person's `minutes` are the human attention recorded on the specs listed for them, each spec once;
a spec with none is counted in `noBasis`, never as zero. The agent's time never enters. Pure: the
caller reads the store."""
from __future__ import annotations

from quenching.common.output import shell_line
from quenching.specs.areas import resolve_person, spec_scope
from quenching.specs.effort import human_view
from quenching.specs.notes import open_ids
from quenching.specs.parse.epics import open_block, presentation_level, unblock_command
from quenching.specs.parse.fields import redact_email
from quenching.specs.parse.tasks import malformed_tasks
from quenching.specs.projects import links

UNASSIGNED = "sem pessoa definida"


def _text(value) -> str:
    return redact_email(" ".join(str(value or "").split()))


def _minutes(info: dict) -> int | None:
    return human_view((info.get("frontmatter") or {}).get("humanEffort"))["total"]


def _responsible(info: dict, cfg: dict) -> list[str]:
    """The owner, else every assignee, as directory ids."""
    scope = spec_scope(info, cfg)
    named = [scope["owner"]] if scope["owner"] else scope["assignees"]
    return list(dict.fromkeys(resolve_person(p, cfg.get("people") or []) for p in named))


def _approvers(cfg: dict) -> list[str]:
    allowed = set(cfg["rolePolicy"]["actions"].get("approve") or ())
    return [p["id"] for p in cfg.get("people") or [] if allowed & set(p.get("roles") or ())]


def spec_waits(info: dict) -> list[tuple[str, str, dict]]:
    """`(kind, reason, extra)` an open spec's own document asks for; a blocked one asks for
    nothing else, and an open block is said beside whatever else blocks it."""
    malformed = malformed_tasks(info.get("text") or "")
    blocked = [t for t in info.get("tasks") or [] if t.get("blocked")]
    reasons, extra = [], {}
    if malformed:
        line = {"line": malformed[0]["line"], "text": _text(malformed[0]["text"])}
        reasons, extra = [f"line {line['line']} is not read as a task: {line['text']}"], {"malformed": line}
    elif blocked:
        reasons = [f"task {blocked[0]['id']} is blocked: {blocked[0]['reason'] or ''}"]
    if (why := open_block(info)) is not None:
        reasons.append(f"blocked: {why} — once answered: `{unblock_command(info['id'])}`")
        extra["openBlock"] = _text(why)
    if reasons:
        return [("blocked", "; ".join(reasons), extra)]
    fm = info.get("frontmatter") or {}
    if info.get("stage") == "ready" and not fm.get("approved") \
            and presentation_level(info) != "epic":
        return [("approval", "ready and not approved", {})]
    return []


def _step(row: dict, cfg: dict, infos: dict[str, dict]) -> dict:
    """The entry of one open step. An owner is asked to close it, and to confirm one an agent wrote."""
    frees = [f"{key[:-1]} {i}" for key in ("specs", "milestones", "projects") for i in links(row, key)]
    asked = "proposed by an agent, to confirm or drop" if row["state"] == "proposed" else "to do"
    history = row.get("history")
    first = history[0] if isinstance(history, list) and history else {}
    owner = row.get("owner")
    specs = links(row, "specs")
    # Only specs hold, and none of these is open: what is left to do is to drop it.
    idle = bool(specs) and not (links(row, "milestones") or links(row, "projects")) \
        and not any((infos.get(s) or {}).get("phase") == "plans" for s in specs)
    drop = shell_line(["cq", "specs", "step-set", row["id"]])
    tail = (f"spec {', '.join(specs)} no longer open, so it holds nothing — `{drop} --drop "
            "\"<reason>\"`") if idle else f"{', '.join(frees)} waits"
    return {"step": row["id"], "title": row.get("name") or row["id"], "kind": "step",
            "state": row["state"], "due": row.get("due"), "minutes": None,
            **{key: held for key in ("specs", "milestones", "projects") if (held := links(row, key))},
            "since": str(first.get("at") or "")[:10] if isinstance(first, dict) else "",
            "reason": f"{asked}{', due ' + str(row['due']) if row.get('due') else ''}; "
                      f"{tail}", **({"holdsNothing": True} if idle else {}),
            "people": [resolve_person(owner, cfg.get("people") or [])] if owner else []}


def entries(infos: dict[str, dict], notes: list[dict], cfg: dict, steps=()) -> list[dict]:
    """One entry per thing that waits: `{spec|milestone|project|step, title, kind, since, reason,
    minutes, people}`, oldest first. `infos` holds the open specs and those a note names; `steps` the open steps."""
    found = [_step(row, cfg, infos) for row in steps]
    people_of = {}
    for key, info in infos.items():
        fm = info.get("frontmatter") or {}
        if info.get("phase") != "plans":
            continue
        for kind, reason, extra in spec_waits(info):
            people_of[key, kind] = _approvers(cfg) if kind == "approval" \
                else _responsible(info, cfg)
            found.append({"spec": key, "kind": kind, "since": str(info.get("date") or ""),
                          "reason": reason, "title": fm.get("title", ""),
                          "minutes": _minutes(info), "people": people_of[key, kind], **extra})
    pending = open_ids(notes)
    owners = {m["id"]: m.get("owner") for m in cfg.get("milestones") or []}
    for note in notes:
        if note["id"] not in pending:
            continue
        kind, ident = note["target"].get("kind"), str(note["target"].get("id"))
        entry = {"kind": note["subject"], "since": str(note.get("at") or "")[:10],
                 "reason": note["text"], "note": note["id"], "minutes": None}
        if kind == "spec":
            info = infos.get(ident)
            fm = (info or {}).get("frontmatter") or {}
            if info is None:
                continue
            entry.update(spec=ident, title=fm.get("title", ""), minutes=_minutes(info),
                         people=_responsible(info, cfg))
        else:
            owner = owners.get(ident) if kind == "milestone" else None
            entry.update({kind: ident, "title": ident, "people": [
                resolve_person(owner, cfg.get("people") or [])] if owner else []})
        found.append(entry)
    for entry in found:
        entry["title"], entry["reason"] = _text(entry["title"]), _text(entry["reason"])
        if not cfg.get("people"):
            entry["people"] = []
        entry["people"] = [_text(p) for p in entry["people"]]
    found.sort(key=lambda e: (e["since"], str(e.get("spec", "")), e["kind"]))
    return found


def _group(person: str | None, name: str, items: list[dict]) -> dict:
    specs = {e["spec"]: e["minutes"] for e in items if e.get("spec")}
    based = [m for m in specs.values() if m is not None]
    return {"person": person, "name": name, "specs": len(specs),
            "minutes": sum(based) if based else None, "noBasis": len(specs) - len(based),
            "items": [{k: v for k, v in e.items() if k != "people"} for e in items]}


def groups(found: list[dict], cfg: dict, person: str | None = None) -> list[dict]:
    """One group per person with something waiting, by id, then `UNASSIGNED`. `person` narrows to
    that one, empty or not."""
    names = {p["id"]: p["name"] for p in cfg.get("people") or []}
    mine: dict[str, list[dict]] = {}
    loose = []
    for entry in found:
        for who in entry["people"]:
            mine.setdefault(who, []).append(entry)
        if not entry["people"]:
            loose.append(entry)
    if person:
        return [_group(person, _text(names.get(person, person)), mine.get(person, []))]
    out = [_group(who, _text(names.get(who, who)), mine[who]) for who in sorted(mine)]
    return out + ([_group(None, UNASSIGNED, loose)] if loose else [])

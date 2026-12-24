"""`effort` — read, fix or withdraw a spec's agent time and human attention.

A read carries the history's range (spec 2801) beside what stands, and the default attention
(spec 2887) where none is fixed. A value is fixed with a
reason; where the history has a base, an agent's minutes also cite, as `#<id>`, a spec with a
measured time, and where it has none they are recorded with `basis: none`.
One a person fixed is not replaced by an agent run, unless the
person said it in the conversation (`--by human-in-context`), and it is withdrawn only with a
reason, leaving in `## Discoveries` who, when, why and the value removed."""
from __future__ import annotations

import re

from quenching.common.frontmatter import parse_frontmatter
from quenching.specs import effort, forecast, iterations, roles
from quenching.specs.backends import open_backend
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.commands.output import Emitter, read_one
from quenching.specs.config import load_config
from quenching.specs.parse.edit import upsert_section
from quenching.specs.parse.fields import (drop_frontmatter_record, has_email, redact_email,
                                          scalar_break, set_frontmatter_record)
from quenching.specs.parse.records import unreadable_reason
from quenching.specs.parse.sections import approval_version, filled_bodies
from quenching.specs.schema import is_done

FIELDS = {"agent": effort.AGENT_RECORD, "human": effort.HUMAN_RECORD}


def _refuse(args, out: Emitter, code: str, message: str, **extra) -> int:
    out.emit(args.json, {"ok": False, "code": code, "message": message, **extra},
             f"error: {message}")
    return 2


def _author(root: str, agent: bool) -> str:
    """The directory person's id, else which kind of run wrote it."""
    cfg = load_config(root)
    person = None
    if cfg.get("people"):
        from quenching.specs.directory import resolve_actor
        person = resolve_actor(root, cfg).get("actor")
    return (person or {}).get("id") or ("agent" if agent else "human")


def _pinned_refusal(args, out: Emitter, info: dict, records: list[str]) -> int | None:
    fm = info["frontmatter"]
    for name in records:
        held = fm.get(name)
        if effort.pinned(held):
            by, why = _shown(held.get("by")), _shown(held.get("why"))
            return _refuse(args, out, "sp-effort-pinned",
                           f"`{name}` was fixed by a person ({by}, {held.get('date')}): {why}. "
                           f"An agent does not replace it; with that person's word in the "
                           f"conversation, pass --by {effort.SPOKEN_BY}", id=info["id"],
                           record=name, by=by, why=why, date=held.get("date"))
    return None


def _shown(value):
    """A stored text as it is repeated: a value written before the e-mail check may hold one."""
    return redact_email(value) if isinstance(value, str) else value


def _removal(name: str, held: dict, by: str, why: str) -> str:
    """One line of the trail: the value removed, who had fixed it, who withdrew it and why."""
    fields = ("minutes",) if name == effort.AGENT_RECORD else effort.PARTS
    value = ", ".join(f"{k} {held.get(k)}" for k in fields)
    return (f"- effort: withdrew `{name}` ({value}; fixed via {held.get('via')} by "
            f"{_shown(held.get('by'))} on {held.get('date')}: {_shown(held.get('why'))}) — "
            f"by {by} on {iterations.today()}: {why}")


def _with_discoveries(info: dict, lines: list[str]) -> str:
    sec = info["sections"].get("Discoveries")
    held = f"{sec['body'].rstrip()}\n" if sec and sec["filled"] else "\n"
    block = f"## Discoveries\n{held}" + "".join(f"{line}\n" for line in lines)
    return upsert_section(info, "Discoveries", block)[0]


def _history(backend) -> list[dict]:
    """The measured specs, parsing only the archived documents that carry a measure."""
    try:
        events, _ = backend.list_events(None, None)
    except BackendRefusal:
        events = []
    return effort.measured(backend.read_archived_marked("agentTime"),
                           forecast.events_by_spec(events))


def agent_history(backend):
    """The `history` of `service.order_front`: the store is read only if a spec asks."""
    return effort.estimator(lambda: _history(backend))


def store_history(store: dict):
    """`agent_history` over a `forecast.read_store` already held, so nothing is read again."""
    return effort.estimator(lambda: effort.measured(
        [i for i in store["archived"] if "agentTime" in i["text"]], store["events"]))


def scope_effort(backend, infos: dict, stories: list[str]) -> tuple[dict, dict]:
    """`(total, {id: spec_minutes})` of the stories of one scope, over the documents already read:
    the history is the archived ones among them, replayed only if an open spec needs it."""
    def history_rows():
        try:
            events, _ = backend.list_events(None, None)
        except BackendRefusal:
            events = []
        return effort.measured([i for i in infos.values() if i.get("phase") == "archive"],
                               forecast.events_by_spec(events))

    history = effort.estimator(history_rows)
    held = {key: effort.spec_minutes(infos[key], history) for key in stories}
    return effort.totals(list(held.items())), held


def _read(backend, info: dict) -> tuple[dict, dict | None]:
    """`(effort, concluded)` of one spec, over one reading of the history."""
    rows = _history(backend)
    held = effort.effort_of(info, {"agent": effort.estimate(rows, info),
                                   "human": effort.default_attention(info)})
    if info.get("phase") != "archive" or not is_done(info.get("frontmatter") or {}):
        return held, None
    try:
        events, _ = backend.list_events(None, None)
    except BackendRefusal:
        events = []
    mine = forecast.events_by_spec(events).get(str(info["id"]), [])
    return held, effort.concluded(rows, info, mine)


def _basis(args, out: Emitter, backend, info: dict, why: str) -> tuple[dict, int | None]:
    """`(fields, refusal)` of an agent's minutes: a measured spec cited passes; with none, a
    history with a base refuses, and one without records that there was none."""
    rows = _history(backend)
    known = {str(r["spec"]) for r in rows} - {str(info["id"])}
    if known.intersection(re.findall(r"#(\d+)", why)):
        return {}, None
    if not effort.has_base(rows, info):
        return {"basis": "none"}, None
    got = effort.estimate(rows, info)
    latest = ", ".join(f"#{e['id']} ({e['minutes']} min)" for e in got["examples"])
    return {}, _refuse(args, out, "sp-effort-no-comparables",
                       f"an agent's minutes cite in --why, as #<id>, a spec with a measured time. "
                       f"The range here is method {got['method']}; its latest specs: {latest}",
                       id=info["id"], examples=got["examples"])


def _concluded_line(done: dict | None) -> str:
    if not done:
        return ""
    got = effort.NO_BASIS if done["measured"] is None else f"{done['measured']} min"
    before = done["before"]
    said = effort.NO_BASIS if not before or before["p50"] is None \
        else f"p50 {before['p50']} · p85 {before['p85']} min as of {before['asOf']}"
    times = "" if done["times"] is None else f" ({done['times']}x)"
    return f"\n  measured {got}{times}; before it was written: {said}"


def cmd_effort(args, root: str, out: Emitter) -> int:
    parts = {k: getattr(args, k) for k in effort.PARTS if getattr(args, k) is not None}
    clear, only = args.clear, args.only
    writes = args.agent is not None or bool(parts)
    if clear and writes:
        return _refuse(args, out, "sp-effort-conflict", "give values or --clear — one of them")
    if only and not clear:
        return _refuse(args, out, "sp-effort-conflict", "--only goes with --clear")
    why = (args.why or "").strip()
    if writes and not why:
        return _refuse(args, out, "sp-effort-no-why", "a fixed value carries its reason: --why")
    if (why or args.by) and not (writes or clear):
        return _refuse(args, out, "sp-effort-conflict",
                       "--why and --by go with a value or with --clear")
    if why and scalar_break(why):
        return _refuse(args, out, "sp-bad-scalar", "`--why` is one line")
    # The address is never repeated back.
    if has_email(why):
        return _refuse(args, out, "sp-effort-bad-why",
                       "`--why` carries no e-mail: it is stored in the spec and is public where "
                       "the store is")
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    info, err = read_one(backend, args.spec, out)
    if err:
        return out.emit_err(args.json, err)
    writes = args.agent is not None or bool(parts)
    if not writes and not args.clear:
        held, done = _read(backend, info)
        out.emit(args.json, {"ok": True, "id": info["id"], "effort": held, "concluded": done,
                             "bands": list(effort.BANDS)},
                 f"{info['id']} — {effort.effort_line(held)}{_concluded_line(done)}")
        return 0

    if args.clear:
        touched = [FIELDS[args.only]] if args.only else list(effort.RECORDS)
    else:
        touched = ([effort.AGENT_RECORD] if args.agent is not None else []) \
            + ([effort.HUMAN_RECORD] if parts else [])
    for name in touched:
        unreadable = unreadable_reason(info, name)
        if unreadable:
            return _refuse(args, out, "sp-record-unreadable", unreadable, id=info["id"],
                           record=name)

    expect = getattr(args, "expect", None)
    if expect is not None and expect != effort.version_of(effort.effort_of(info)):
        return _refuse(args, out, "sp-effort-changed",
                       "the fixed effort changed after it was read; nothing was written", id=info["id"])

    agent = roles.is_agent_run()
    spoken = args.by == effort.SPOKEN_BY
    if agent and not spoken:
        refused = _pinned_refusal(args, out, info, touched)
        if refused is not None:
            return refused

    text = info["text"]
    if args.clear:
        fm = info["frontmatter"]
        if not why and any(effort.pinned(fm.get(name)) for name in touched):
            return _refuse(args, out, "sp-effort-no-why",
                           "withdrawing a value a person fixed carries its reason: --why")
        by = effort.SPOKEN_BY if spoken else _author(root, agent)
        trail = [_removal(name, fm[name], by, why) for name in touched
                 if effort.fixed(fm.get(name)) and (why or effort.pinned(fm[name]))]
        if trail:
            text = _with_discoveries(info, trail)
        for name in touched:
            text = drop_frontmatter_record(text, name)
    else:
        stamp = {"via": "human" if spoken or not agent else "agent",
                 "by": effort.SPOKEN_BY if spoken else _author(root, agent),
                 "why": why, "date": iterations.today()}
        if args.agent is not None:
            minutes = effort.minutes_of(args.agent)
            if minutes is None:
                return _refuse(args, out, "sp-effort-bad-value",
                               f"`--agent` takes whole minutes — got '{args.agent}'")
            if minutes > effort.AGENT_MAX:
                return _refuse(args, out, "sp-effort-bad-value",
                               f"`--agent` takes at most {effort.AGENT_MAX} minutes, a week of "
                               "work without a pause: past it this is not one spec, split it")
            basis = {}
            if stamp["via"] == "agent":
                basis, refused = _basis(args, out, backend, info, why)
                if refused is not None:
                    return refused
            text = set_frontmatter_record(text, effort.AGENT_RECORD,
                                          {"minutes": minutes, **stamp, **basis})
        if parts:
            held = effort.fixed(info["frontmatter"].get(effort.HUMAN_RECORD))
            # A part is kept only from the same hand: a person's stamp never adopts an agent's.
            if held.get("via") != stamp["via"]:
                held = {}
            merged = {}
            for part in effort.PARTS:
                given = parts.get(part, held.get(part))
                if given is None:
                    return _refuse(args, out, "sp-effort-incomplete",
                                   f"a first value of yours carries --decide, --review and "
                                   f"--act (0 is a value) — `{part}` is missing")
                merged[part] = effort.band_of(given)
                if merged[part] is None:
                    bands = ", ".join(str(b) for b in effort.BANDS)
                    return _refuse(args, out, "sp-effort-bad-band",
                                   f"`--{part}` is one of {bands} minutes — got '{given}'; past "
                                   f"{effort.BANDS[-1]}, split the spec or record "
                                   f"{effort.BANDS[-1]} and say so in --why",
                                   bands=list(effort.BANDS))
            text = set_frontmatter_record(text, effort.HUMAN_RECORD, {**merged, **stamp})

    if text != info["text"]:
        backend.write_spec(info, text)
    after = effort.effort_of({"frontmatter": parse_frontmatter(text)})
    out.emit(args.json, {"ok": True, "id": info["id"], "effort": after},
             f"{info['id']} — {effort.effort_line(after)}")
    return 0


def _person(args, cfg: dict, root: str) -> tuple[str | None, str | None]:
    """`(person id, refusal message)` of `--person`: an id, a handle or `@me`."""
    value = (args.person or "").strip()
    if not value:
        return None, None
    from quenching.specs.areas import resolve_person
    from quenching.specs.directory import resolve_actor
    actor = resolve_actor(root, cfg)["actor"] if value == "@me" and cfg["people"] else None
    pid = resolve_person(value, cfg["people"], actor)
    if pid in {p["id"] for p in cfg["people"]}:
        return pid, None
    # The value is not repeated: it may be an address.
    return None, ("`--person` takes a person of `specs.people` (id, handle or @me); "
                  + ("none matches" if cfg["people"] else "this store declares no people"))


def _open_steps(backend) -> list[dict]:
    from quenching.specs import steps
    from quenching.specs.commands.steps import read_steps
    return steps.holding(read_steps(backend)[0])


def cmd_waiting(args, root: str, out: Emitter) -> int:
    """What waits for each person, with the attention it asks for (`quenching.specs.waiting`)."""
    from quenching.specs import notes as notes_model, waiting
    from quenching.specs.parse import derive_info
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    if backend is None:
        return _refuse(args, out, "sp-waiting-no-store", "this repository declares no specs store")
    cfg = load_config(root)
    person, refusal = _person(args, cfg, root)
    if refusal:
        return _refuse(args, out, "sp-unknown-person", refusal)
    try:
        notes = notes_model.parse_notes(backend.read_log("notes"))
    except BackendRefusal:
        notes = []      # only the git store holds notes
    listed = backend.list_specs("plans")
    held = {str(s["id"]): s for s in listed}
    # A question may sit on a spec already archived.
    named = {str(n["target"].get("id")) for n in notes
             if n["id"] in notes_model.open_ids(notes) and n["target"].get("kind") == "spec"}
    if named - set(held):
        held.update({str(s["id"]): s for s in backend.list_specs("archive")
                     if str(s["id"]) in named})
    batch = backend.read_specs([s["id"] for s in held.values()])
    infos = {key: batch.get(str(s["id"])) or derive_info(s, "") for key, s in held.items()}
    found = waiting.groups(waiting.entries(infos, notes, cfg, _open_steps(backend)), cfg, person)
    if getattr(args, "versions", False):
        for item in (i for group in found for i in group["items"] if i["kind"] == "approval"):
            info = infos[str(item["spec"])]
            item["version"] = approval_version(item["spec"], info["frontmatter"].get("title"),
                                               filled_bodies(info["sections"]), root)
    obj = {"ok": True, "people": len(cfg["people"]), "groups": found}
    lines = []
    if not cfg["people"]:
        obj["hint"] = "declare `specs.people` in the store's quenching.json to split by person"
    for group in found:
        minutes = effort.NO_BASIS if group["minutes"] is None else f"{group['minutes']} min"
        lines.append(f"{group['name']} — {group['specs']} specs, attention {minutes} "
                     f"({effort.NO_BASIS} in {group['noBasis']})")
        for item in group["items"]:
            target = item.get("spec") or item.get("milestone") or item.get("project") \
                or f"step {item['step']}"
            held_minutes = effort.NO_BASIS if item["minutes"] is None else f"{item['minutes']} min"
            lines.append(f"  {target}  [{item['kind']}] {item['title'][:48]} · {held_minutes}\n"
                         f"       {item['reason']}")
    if not found:
        lines.append("nothing waits for anyone")
    if "hint" in obj:
        lines.append(obj["hint"])
    out.emit(args.json, obj, "\n".join(lines))
    return 0

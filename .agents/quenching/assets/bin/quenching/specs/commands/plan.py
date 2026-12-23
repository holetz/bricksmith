"""`milestone`, `milestones` and `milestone-set` — the agreed dates and the specs that serve them.

`milestone` writes a spec's `milestones` list through the backend: a value SETS the whole list
(comma-separated), `--add`/`--remove` edit it, `--clear` empties it; the older `milestone:` key is
read and dropped from the spec on any write. `milestones` lists the declared milestones with their
state on today's UTC day or, given an id, its whole scope (`milestone_scope`) and what is still
missing. `milestone-set` creates, edits, delivers and removes a milestone in the store's config."""
from __future__ import annotations

import json
import re

from quenching.specs.areas import spec_scope
from quenching.specs.backends import open_backend
from quenching.specs.commands.output import Emitter, display_locator, read_one
from quenching.specs.config import load_config
from quenching.specs.contract import CONTRACTS, envelope
from quenching.common.config import config_name
from quenching.specs.areas import resolve_person
from quenching.specs.directory import resolve_actor
from quenching.specs.iterations import (_day, declared_milestones, done_when, milestone_state,
                                        spec_plan)
from quenching.specs.milestone_scope import ScopeIndex, load_scope, read_infos
from quenching.specs.parse.tasks import malformed_field, spec_progress
from quenching.specs.parse.fields import (scalar_break, set_frontmatter_key,
                                          strip_frontmatter_keys)


def _refuse(args, out: Emitter, code: str, message: str, **extra) -> int:
    out.emit(args.json, {"ok": False, "code": code, "field": args.field, "message": message,
                         **extra}, f"error: {message}")
    return 2


def unknown(field: str, value: str, cfg: dict) -> dict:
    """The refusal for an id `specs.milestones` does not declare."""
    known = [i["id"] for i in cfg.get(f"{field}s") or []]
    return {"ok": False, "code": f"sp-unknown-{field}", "given": value, "known": known,
            "message": f"`{value}` is no {field} of the store — declare it in "
                       f"`specs.{field}s` (known: {', '.join(known) or 'none'})"}


def _ids(values) -> list[str]:
    """Comma-separated ids across repeated flags, in order, without repeats."""
    out: list[str] = []
    for value in values or []:
        for ident in str(value).split(","):
            ident = ident.strip()
            if ident and ident not in out:
                out.append(ident)
    return out


def cmd_plan_field(args, root: str, out: Emitter) -> int:
    """Read or set the spec's `milestones`. `args.field` names it."""
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    info, err = read_one(backend, args.spec, out)
    if err:
        return out.emit_err(args.json, err)
    cfg = load_config(root)
    current = declared_milestones(info["frontmatter"])
    clear = getattr(args, "clear", False)
    added, removed = _ids(getattr(args, "add", None)), _ids(getattr(args, "remove", None))
    if (args.value is not None and (clear or added or removed)) or (clear and (added or removed)):
        return _refuse(args, out, "sp-scope-conflict",
                       "give a value, --clear, or --add/--remove — one of them")

    if args.value is None and not (clear or added or removed):
        plan = spec_plan(info, cfg, scope=load_scope(backend, cfg))
        shown = ", ".join(current) or "(none)"
        if plan["milestoneDue"]:
            shown += f"  (due {plan['milestoneDue']})"
        out.emit(args.json, {"ok": True, "id": info["id"], "milestone": plan["milestone"],
                             "milestones": current, "plan": plan},
                 f"{info['id']} — milestone: {shown}")
        return 0

    if args.value is not None:
        bad = scalar_break(args.value)
        wanted = _ids([args.value])
        if bad or not wanted:
            return _refuse(args, out, "sp-bad-scalar", f"`milestones:` takes ids on one line — "
                                                       f"got {bad or 'nothing'}")
        added = wanted
    else:
        wanted = [] if clear else [m for m in current if m not in removed]
        wanted += [m for m in added if m not in wanted]
    known = {m["id"] for m in cfg.get("milestones") or []}
    for ident in added:
        if ident not in known:
            refusal = unknown("milestone", ident, cfg)
            out.emit(args.json, {**refusal, "field": "milestone"}, f"error: {refusal['message']}")
            return 2
    if wanted != current or info["frontmatter"].get("milestone"):
        text = strip_frontmatter_keys(info["text"], ("milestone", "milestones"))
        if wanted:
            text = set_frontmatter_key(text, "milestones", f"[{', '.join(wanted)}]")
        if text != info["text"]:
            backend.write_spec(info, text)
    previous = current[0] if current else None
    obj = {"ok": True, "id": info["id"], "milestone": wanted[0] if wanted else None,
           "milestones": wanted, "previous": previous, "previousMilestones": current}
    shown = ", ".join(wanted) if wanted else "cleared"
    out.emit(args.json, obj, f"{info['id']} — milestone: {shown}"
             + (f"  (was {', '.join(current)})" if current and current != wanted else ""))
    return 0


def _rows(root: str, ident: str, cfg: dict, out: Emitter, as_json: bool):
    """`(view, None)` of one milestone's scope — every spec in it, the story totals and what is
    missing — or `(None, exit)`."""
    backend, err = open_backend(root)
    if err:
        return None, out.emit_err(as_json, err)
    infos = read_infos(backend)
    index = ScopeIndex(infos, cfg)
    live = {m["id"] for m in cfg["milestones"] if not m.get("delivered")}
    listed = {str(s["id"]): s for s in backend.list_specs(None)}
    rows = []
    for key, why in index.of(ident).items():
        info, s = infos[key], listed[key]
        checked, blocked, total = spec_progress(info)
        rows.append({"id": s["id"], "title": info["frontmatter"].get("title", ""),
                     "phase": s["phase"], "path": display_locator(s["path"], root),
                     "stage": info["stage"],
                     "tasks": {"checked": checked, "blocked": blocked, "total": total},
                     **malformed_field(info),
                     "team": spec_scope(info, cfg)["team"],
                     "milestone": spec_plan(info, cfg, scope=index)["milestone"],
                     "milestones": declared_milestones(info["frontmatter"]),
                     **why,
                     "otherMilestones": sorted(m for m in index.for_spec(key)
                                               if m != ident and m in live),
                     "story": index.is_story(key), "done": index.done(key),
                     "blocked": index.blocked(key)})
    rows.sort(key=lambda r: (not str(r["id"]).isdigit(), int(r["id"]) if
                             str(r["id"]).isdigit() else 0, str(r["id"])))
    stories = [r for r in rows if r["story"]]
    missing = [r for r in stories if not r["done"]]
    totals = {"total": len(stories), "done": len(stories) - len(missing),
              "remaining": len(missing), "blocked": sum(1 for r in missing if r["blocked"])}
    keys = ("id", "title", "stage", "via", "because", "otherMilestones", "blocked")
    return {"count": len(rows), "specs": rows, "totals": totals,
            "missing": [{k: r[k] for k in keys} for r in missing],
            "unresolved": sorted(index.unresolved.get(ident, set()))}, None


def _emit_json(obj: dict, kind: str, args) -> int:
    name = getattr(args, "contract", None)
    print(json.dumps(envelope(obj, kind, name) if name in CONTRACTS else obj,
                     indent=2, ensure_ascii=False))
    return 0


def _plan_view(args, root: str, out: Emitter, field: str) -> int:
    """`milestones`: the list, or one milestone and its specs. `field` is the singular."""
    cfg = load_config(root)
    items = [{**i, "state": milestone_state(i)} for i in cfg[f"{field}s"]]
    ident = getattr(args, field, None)
    kind = f"{field}List"
    if ident:
        item = next((i for i in items if i["id"] == ident), None)
        if item is None:
            refusal = unknown(field, ident, cfg)
            out.emit(args.json, refusal, f"error: {refusal['message']}")
            return 2
        view, code = _rows(root, ident, cfg, out, args.json)
        if view is None:
            return code
        obj = {"ok": True, field: item, **view}
        if args.json:
            return _emit_json(obj, f"{field}Detail", args)
        print(_line(field, item))
        totals = view["totals"]
        if view["specs"]:
            print(f"  stories: {totals['total']} · done {totals['done']} · missing "
                  f"{totals['remaining']} · blocked {totals['blocked']}")
        for r in view["specs"]:
            why = r["via"] + (f" of {r['because']}" if r["because"] else "")
            print(f"  {r['id']}  {r['title'][:50]}  [{r['phase']} · {r['stage']}]  "
                  f"{r['tasks']['checked']}/{r['tasks']['total']}  ({why})"
                  + (" · done" if r["done"] else "")
                  + (f" · also {', '.join(r['otherMilestones'])}" if r["otherMilestones"] else "")
                  + (f" · {len(r['malformedTasks'])} malformed (sp-task-malformed)"
                     if r.get("malformedTasks") else ""))
        if view["unresolved"]:
            print(f"  not in the store: {', '.join(view['unresolved'])}")
        if not view["specs"]:
            print(f"  no spec names {field} {ident}")
        return 0
    team = getattr(args, "team", None)
    if team:
        items = [i for i in items if i.get("team") == team]
    obj = {"ok": True, "count": len(items), f"{field}s": items}
    if args.json:
        return _emit_json(obj, kind, args)
    if not items:
        print(f"no {field}s" + (" match" if team else
                                f" declared — `specs.{field}s` in the store's quenching.json"))
        return 0
    print(f"{field}s ({len(items)})")
    for i in items:
        print("  " + _line(field, i))
    return 0


def _line(field: str, item: dict) -> str:
    return (f"{item['id']}  team: {item.get('team') or '—'}  due: {item.get('due') or '—'}  "
            f"[{item['state']}]")


def cmd_milestones(args, root: str, out: Emitter) -> int:
    """The declared milestones (`--team` narrows), or one and the specs that deliver it."""
    return _plan_view(args, root, out, "milestone")


_SET_FLAGS = ("name", "due", "owner", "done_when", "delivered")


def cmd_milestone_set(args, root: str, out: Emitter) -> int:
    """Create or edit one milestone of the store's config, deliver it (`--delivered`) or
    remove it; no flag reads it. An empty `--due`, `--owner`, `--name` or `--delivered` clears
    that field, and `--done-when` SETS the list (`[x] text` marks one done)."""
    args.field = "milestone"
    ident = args.milestone.strip()
    cfg = load_config(root)
    held = next((m for m in cfg["milestones"] if m["id"] == ident), None)
    given = {k: getattr(args, k, None) for k in _SET_FLAGS}
    given = {k: v for k, v in given.items() if v is not None}
    remove = bool(getattr(args, "remove", False))
    if remove and given:
        return _refuse(args, out, "sp-scope-conflict", "--remove takes no other flag")
    if not given and not remove:
        if held is None:
            refusal = unknown("milestone", ident, cfg)
            out.emit(args.json, refusal, f"error: {refusal['message']}")
            return 2
        item = {**held, "state": milestone_state(held)}
        out.emit(args.json, {"ok": True, "milestone": item}, _line("milestone", item))
        return 0
    if not ident or scalar_break(ident) or any(c in ident for c in ",[] "):
        return _refuse(args, out, "sp-bad-scalar", "a milestone id is one word, with no comma")
    if remove and held is None:
        refusal = unknown("milestone", ident, cfg)
        out.emit(args.json, refusal, f"error: {refusal['message']}")
        return 2
    changes: dict = {}
    for key in ("name", "due", "owner", "delivered"):
        if key not in given:
            continue
        value = given[key].strip()
        if scalar_break(value) or re.search(r"[^\s@<>]+@[^\s@<>]+\.", value):
            return _refuse(args, out, "sp-bad-scalar",
                           f"`--{key}` takes one line with no e-mail")
        if value and key in ("due", "delivered") and not _day(value):
            return _refuse(args, out, "sp-bad-due", f"'{value}' is not a real YYYY-MM-DD date",
                           given=value)
        if value and key == "owner" and cfg["people"]:
            actor = resolve_actor(root, cfg)["actor"] if value == "@me" else None
            person = resolve_person(value, cfg["people"], actor)
            if person not in {p["id"] for p in cfg["people"]}:
                return _refuse(args, out, "sp-unknown-person",
                               f"`{value}` is no person of `specs.people`", given=value)
            value = person
        changes[key] = value or None
    if "done_when" in given:
        before = {r["text"]: r["done"] for r in (held or {}).get("doneWhen") or []}
        rows = done_when(given["done_when"])
        for row in rows:
            row["done"] = row["done"] or before.get(row["text"], False)
        changes["doneWhen"] = rows or None
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    if not hasattr(backend, "update_config"):
        return _refuse(args, out, "sp-milestone-unsupported",
                       "only the git store holds a writable config: declare the milestone in "
                       f"`specs.milestones` of {config_name(cfg.get('path'))}")
    if remove:
        listed = backend.list_specs("plans")
        batch = backend.read_specs([i["id"] for i in listed])
        citing = [str(i["id"]) for i in listed if ident in declared_milestones(
            (batch.get(str(i["id"])) or {}).get("frontmatter") or {})]
        if citing:
            return _refuse(args, out, "sp-milestone-in-use",
                           f"open specs still cite `{ident}`: {', '.join(citing)}", specs=citing)

    def apply(specs: dict) -> dict:
        # A list the branch does not hold yet is seeded from the one in effect, never emptied.
        listed = specs.get("milestones")
        if not isinstance(listed, list):
            listed = [{k: v for k, v in m.items() if v not in (None, [])}
                      for m in cfg["milestones"]]
        entries, found = [], False
        for entry in listed:
            if not (isinstance(entry, dict) and str(entry.get("id", "")).strip() == ident):
                entries.append(entry)
                continue
            found = True
            if not remove:
                entries.append({k: v for k, v in {**entry, **changes}.items() if v is not None})
        if not found and not remove:
            entries.append({"id": ident, **{k: v for k, v in changes.items() if v is not None}})
        return {**specs, "milestones": entries}

    backend.update_config(apply)
    if remove:
        out.emit(args.json, {"ok": True, "removed": ident}, f"milestone {ident}: removed")
        return 0
    item = next(m for m in load_config(root)["milestones"] if m["id"] == ident)
    item = {**item, "state": milestone_state(item)}
    out.emit(args.json, {"ok": True, "milestone": item, "created": held is None},
             _line("milestone", item))
    return 0

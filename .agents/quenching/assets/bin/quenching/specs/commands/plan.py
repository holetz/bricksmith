"""`milestone`, `milestones` and `milestone-set` — the agreed dates and the specs that serve them.

`milestone` writes a spec's `milestones` list through the backend: a value SETS the whole list
(comma-separated), `--add`/`--remove` edit it, `--clear` empties it; the older `milestone:` key is
read and dropped from the spec on any write. `milestones` lists the declared milestones with their
state on today's UTC day or, given an id, its whole scope (`milestone_scope`) and what is still
missing. `milestone-set` creates, edits, delivers and removes a milestone's element in the store,
and `milestone-order` writes which milestone comes before which."""
from __future__ import annotations

import json
import re

from quenching.specs import activity
from quenching.specs.areas import spec_scope
from quenching.specs.backends import open_backend
from quenching.specs.backends.base import BackendRefusal, SpecBackend
from quenching.specs.commands.output import Emitter, display_locator, read_one
from quenching.specs.config import load_config
from quenching.specs.contract import CONTRACTS, envelope
from quenching.common.config import config_name
from quenching.specs.areas import resolve_person
from quenching.specs.directory import resolve_actor
from quenching.specs.elements import absorb, declared_problem, revise, valid_id
from quenching.specs.iterations import (_day, declared_milestones, done_when, milestone_state,
                                        spec_plan, unread_milestone)
from quenching.specs.members import fetching_off
from quenching.specs.okrs import printable
from quenching.common.frontmatter import parse_frontmatter
from quenching.specs.milestone_scope import load_scope, read_infos, store_index
from quenching.specs.notehint import hint_line, note_hint
from quenching.specs.parse.tasks import malformed_field, spec_progress
from quenching.specs.projects import links
from quenching.specs.roles import is_agent_run
from quenching.specs.parse.fields import (has_email, scalar_break, set_frontmatter_key,
                                          strip_frontmatter_keys)


def _refuse(args, out: Emitter, code: str, message: str, **extra) -> int:
    out.emit(args.json, {"ok": False, "code": code, "field": args.field, "message": message,
                         **extra}, f"error: {message}")
    return 2


def unknown(field: str, value: str, cfg: dict) -> dict:
    """The refusal for an id `specs.milestones` does not declare."""
    known = [i["id"] for i in cfg.get(f"{field}s") or []]
    if field == "milestone" and unread_milestone(value, cfg):
        refused = any(i.get("code") == "sp-store-read-refused" for i in cfg["planIssues"])
        if refused:
            why = ("is none of the milestones read, and a read was refused (see `storeRead`), so "
                   "whether it exists is unknown; nothing was written")
        else:
            why = ("could not be read from the store — its element is no JSON object (see "
                   "`cq specs doctor`), so it may exist and nothing was written")
    else:
        why = f"is no {field} of the store — declare it in `specs.{field}s`"
    return {"ok": False, "code": f"sp-unknown-{field}", "given": value, "known": known,
            "message": f"`{value}` {why} (known: {', '.join(known) or 'none'})"}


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
    clear, absent = getattr(args, "clear", False), []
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
        absent = [m for m in removed if m not in current]
        if absent and len(absent) == len(removed):
            return _refuse(args, out, "sp-not-linked", f"spec {info['id']} holds no milestone "
                           f"`{printable(', '.join(absent))}`: nothing was written", given=absent)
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
           "milestones": wanted, "previous": previous, "previousMilestones": current,
           **({"notListed": absent} if absent else {})}
    newly = [m for m in wanted if m not in current]
    hint = note_hint(backend, cfg, root, info["id"], {"milestones": newly}) if newly else {}
    obj.update(hint)
    shown = ", ".join(wanted) if wanted else "cleared"
    if absent:
        shown += f"  (not listed: {printable(', '.join(absent))})"
    out.emit(args.json, obj, f"{info['id']} — milestone: {shown}"
             + (f"  (was {', '.join(current)})" if current and current != wanted else "")
             + hint_line(hint))
    return 0


def _batch_rows(raw: str) -> tuple[list[dict] | None, str | None]:
    """`(rows, problem)` of `--batch`: each row `{spec, milestones, project}`, one per spec."""
    try:
        loaded = json.loads(raw)
    except (ValueError, RecursionError):
        return None, "`--batch` is no JSON"
    if not isinstance(loaded, list) or not loaded:
        return None, "`--batch` is a list of at least one row"
    rows, seen = [], set()
    for row in loaded:
        if not isinstance(row, dict):
            return None, "each row is an object"
        ident = str(row.get("spec", "")).strip().removeprefix("#")
        if not (ident.isascii() and ident.isdigit()):
            return None, f"`spec` is a spec id, not `{printable(ident)}`"
        extra = sorted(set(row) - {"spec", "milestones", "project"})
        if extra:
            return None, f"spec {ident}: `{printable(', '.join(extra))}` is no key of a row"
        wanted, project = row.get("milestones"), row.get("project")
        wanted = [wanted] if isinstance(wanted, str) else [] if wanted is None else wanted
        if not (isinstance(wanted, list) and all(isinstance(m, str) for m in wanted)
                and isinstance(project, (str, type(None)))):
            return None, f"spec {ident}: `milestones` is a list of ids and `project` one id"
        wanted, project = _ids(wanted), (project or "").strip() or None
        if not (wanted or project):
            return None, f"spec {ident}: a row takes a milestone, a project or both"
        if int(ident) in seen:
            return None, f"spec {ident} has two rows"
        seen.add(int(ident))
        rows.append({"spec": int(ident), "milestones": wanted, "project": project})
    return rows, None


def _with_milestones(added: list[str]):
    """The edit of one document: `added` after the milestones it holds, as `milestone` writes."""
    def edit(text: str) -> str:
        current = declared_milestones(parse_frontmatter(text))
        wanted = current + [m for m in added if m not in current]
        if wanted == current:
            return text
        text = strip_frontmatter_keys(text, ("milestone", "milestones"))
        return set_frontmatter_key(text, "milestones", f"[{', '.join(wanted)}]")
    return edit


def cmd_place(args, root: str, out: Emitter) -> int:
    """Link several specs to milestones and projects in ONE commit. Every row is checked before
    anything is written, and one that cannot be placed refuses the whole batch by its spec."""
    from quenching.specs.commands.projects import composite_ids, find_project, project_change
    args.field = "milestone"
    rows, problem = _batch_rows(args.batch)
    if problem:
        return _refuse(args, out, "sp-place-invalid", f"{problem}; nothing was written")
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    fetch_first(backend)    # judge the rows against what the remote holds, not this clone's view
    cfg = load_config(root)
    if not hasattr(backend, "write_batch"):
        return _refuse(args, out, "sp-place-unsupported", "only the git store writes a batch in "
                       f"one commit; `{backend.name}` cannot, and nothing was written")
    held = {int(s["id"]): s["phase"] for s in backend.list_specs(None)}
    known = {m["id"] for m in cfg["milestones"]}
    projects: dict[str, list[str]] = {}
    for row in rows:
        ident = row["spec"]
        if ident not in held:
            return _refuse(args, out, "sp-not-found",
                           f"spec {ident} is not in this store; nothing was written", spec=ident)
        if held[ident] != "plans":
            return _refuse(args, out, "sp-place-closed",
                           f"spec {ident} is closed; nothing was written", spec=ident)
        for milestone in row["milestones"]:
            if milestone not in known:
                refusal = unknown("milestone", milestone, cfg)
                return _refuse(args, out, refusal["code"], f"spec {ident}: {refusal['message']}",
                               spec=ident, given=milestone, known=refusal["known"])
        if row["project"]:
            projects.setdefault(row["project"], []).append(str(ident))
    for project, specs in projects.items():
        _, refusal = find_project(backend, cfg, project)
        if refusal:
            return _refuse(args, out, refusal["code"],
                           f"spec {specs[0]}: {refusal['message']}", spec=int(specs[0]),
                           given=project)
    def declared(specs: dict, held: set[str]) -> None:
        # Runs on every attempt: another clone may have removed a milestone meanwhile.
        listed = specs.get("milestones")
        listed = cfg["fileDeclared"].get("milestones") if listed is None else listed
        now = held | {str(e.get("id", "")).strip()
                      for e in (listed if isinstance(listed, list) else []) if isinstance(e, dict)}
        for row in rows:
            for milestone in row["milestones"]:
                if milestone not in now:
                    left = {**cfg, "milestones": [m for m in cfg["milestones"] if m["id"] in now]}
                    refusal = unknown("milestone", milestone, left)
                    raise BackendRefusal({**refusal, "exit": 2, "spec": row["spec"],
                                          "message": f"spec {row['spec']}: {refusal['message']}; "
                                                     "nothing was written"})

    at = activity.stamp(activity.now_utc())
    changes = {project: project_change(
        backend, cfg, project, {}, given={}, asked={"add": specs},
        composites=composite_ids(backend, specs), why=None, at=at, create=False)
        for project, specs in projects.items()}
    backend.write_batch({r["spec"]: _with_milestones(r["milestones"]) for r in rows}, changes,
                        f"place {' '.join(str(r['spec']) for r in rows)}", check=declared)
    out.emit(args.json, {"ok": True, "count": len(rows), "placed": rows},
             "\n".join([f"placed {len(rows)} spec(s):"]
                       + [f"  {r['spec']} → " + ", ".join(
                           [*r["milestones"], *([f"project {r['project']}"] if r["project"]
                                                else [])]) for r in rows]))
    return 0


def scope_view(backend, root: str, cfg: dict, infos: dict, index, scope: dict,
               milestone: str | None = None) -> dict:
    """Every spec of one `scope` (`{id: {via, because}}`) with the story totals and what is
    missing — the view a milestone and a project share. `milestone` is the one it is the scope of."""
    live = {m["id"] for m in cfg["milestones"] if not m.get("delivered")}
    listed = {str(s["id"]): s for s in backend.list_specs(None)}
    rows = []
    for key, why in scope.items():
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
                                               if m != milestone and m in live),
                     "story": index.is_story(key), "done": index.done(key),
                     "blocked": index.blocked(key)})
    rows.sort(key=lambda r: (not str(r["id"]).isdigit(), int(r["id"]) if
                             str(r["id"]).isdigit() else 0, str(r["id"])))
    stories = [r for r in rows if r["story"]]
    missing = [r for r in stories if not r["done"]]
    from quenching.specs.commands.effort import scope_effort     # deferred: `status` imports here
    total, minutes = scope_effort(backend, infos, [str(r["id"]) for r in stories])
    for r in stories:
        r["effort"] = {k: minutes[str(r["id"])][k] for k in ("agent", "human")}
    totals = {"total": len(stories), "done": len(stories) - len(missing),
              "remaining": len(missing), "blocked": sum(1 for r in missing if r["blocked"])}
    keys = ("id", "title", "stage", "via", "because", "otherMilestones", "blocked")
    held = index.impediments(milestone) if milestone else {}
    view = {"count": len(rows), "specs": rows, "totals": totals, "effort": total,
            "missing": [{k: r[k] for k in keys} for r in missing]}
    if milestone:
        view["impediments"] = [{**{k: r[k] for k in keys}, "why": held[str(r["id"])][0],
                                "waiting": held[str(r["id"])][1]}
                               for r in missing if str(r["id"]) in held]
        view["unresolved"] = sorted(index.unresolved.get(milestone, set()))
    return view


def scope_steps(backend, scope, milestones, projects=()) -> dict:
    """`{steps: [...]}`, or `{}`: the human steps of a milestone or a project (`steps.of_scope`),
    with the specs, milestones and projects each one holds."""
    read = getattr(backend, "read_elements", None)     # never raises; only the git store has it
    held = read("step")[0] if read else []
    if not held:
        return {}
    from quenching.specs import steps
    from quenching.specs.projects import links
    found = [{**steps.brief(i), **{k: links(i, k) for k in steps.LINKS if links(i, k)}}
             for i in steps.of_scope(held, scope, milestones, projects)]
    found.sort(key=lambda r: (r["state"] not in steps.HOLDING, r["due"] or "9999", r["id"]))
    return {"steps": found} if found else {}


def _rows(root: str, ident: str, cfg: dict, out: Emitter, as_json: bool):
    """`(view, None)` of one milestone's scope, or `(None, exit)`."""
    backend, err = open_backend(root)
    if err:
        return None, out.emit_err(as_json, err)
    infos = read_infos(backend)
    index = store_index(backend, infos, cfg)
    scope = index.of(ident)
    return {**scope_view(backend, root, cfg, infos, index, scope, ident),
            **scope_steps(backend, scope, [ident])}, None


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
        if view["specs"]:
            from quenching.specs.effort import totals_text
            print(totals_text(view["effort"]))
        for r in view["specs"]:
            why = r["via"] + (f" of {r['because']}" if r["because"] else "")
            print(f"  {r['id']}  {r['title'][:50]}  [{r['phase']} · {r['stage']}]  "
                  f"{r['tasks']['checked']}/{r['tasks']['total']}  ({why})"
                  + (" · done" if r["done"] else "")
                  + (f" · also {', '.join(r['otherMilestones'])}" if r["otherMilestones"] else "")
                  + (f" · {len(r['malformedTasks'])} malformed (sp-task-malformed)"
                     if r.get("malformedTasks") else ""))
        for r in view["impediments"]:
            print(f"  impeded by {r['id']} ({r['why']}"
                  + (f", awaited by {', '.join(r['waiting'])}" if r["waiting"] else "") + ")"
                  + (f" · also {', '.join(r['otherMilestones'])}" if r["otherMilestones"] else ""))
        for row in view.get("steps", ()):
            print(f"  step {row['id']} [{row['state']}] {row['name']}  owner: {row['owner'] or '—'}"
                  f"  due: {row['due'] or '—'}")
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
            f"[{item['state']}]" + (f"  order: {item['order']}" if item.get("order") else ""))


def cmd_milestones(args, root: str, out: Emitter) -> int:
    """The declared milestones (`--team` narrows), or one and the specs that deliver it."""
    return _plan_view(args, root, out, "milestone")


_SET_FLAGS = ("name", "due", "owner", "done_when", "delivered", "motive", "text")


def cmd_milestone_set(args, root: str, out: Emitter) -> int:
    """Create or edit one milestone, deliver it (`--delivered`) or remove it; no flag reads it.
    An empty `--due`, `--owner`, `--name`, `--delivered`, `--motive` or `--text` clears that field,
    and `--done-when` SETS the list (`[x] text` marks one done).

    The milestone is written as a store element with its history (`--why` says why it changed),
    and its `specs.milestones` entry leaves in the same commit. An id that cannot name a file, of
    a milestone declared before elements, is still edited in that list."""
    args.field = "milestone"
    ident = args.milestone.strip()
    cfg = load_config(root)
    held = next((m for m in cfg["milestones"] if m["id"] == ident), None)
    given = {k: getattr(args, k, None) for k in _SET_FLAGS}
    given = {k: v for k, v in given.items() if v is not None}
    why = (getattr(args, "why", None) or "").strip() or None
    remove = bool(getattr(args, "remove", False))
    if remove and (given or why):
        return _refuse(args, out, "sp-scope-conflict", "--remove takes no other flag")
    if why and not given:
        return _refuse(args, out, "sp-scope-conflict",
                       "--why explains a change: give the field that changes")
    expected = getattr(args, "expect_due", None)
    if expected is not None and expected.strip() and not _day(expected.strip()):
        return _refuse(args, out, "sp-bad-due", f"`--expect-due` takes a real YYYY-MM-DD date or "
                       f"nothing, not '{expected}'", given=expected)
    if expected is not None and not given and not remove:
        return _refuse(args, out, "sp-scope-conflict",
                       "--expect-due guards a write: give the field that changes")

    def expect(found: dict | None) -> None:
        """Refuses when the milestone no longer holds the date the writer saw (`--expect-due`)."""
        held_due = str(_day(str((found or {}).get("due") or "")) or "")  # what a reader shows
        if expected is not None and held_due != expected.strip():
            raise _changed(f"the date of `{ident}` is `{held_due or 'none'}`, not `{expected or 'none'}`")
    if not given and not remove:
        if held is None:
            refusal = unknown("milestone", ident, cfg)
            out.emit(args.json, refusal, f"error: {refusal['message']}")
            return 2
        item = {**held, "state": milestone_state(held)}
        out.emit(args.json, {"ok": True, "milestone": item}, _line("milestone", item))
        return 0
    # The shape of an id binds creation only: a declared one must stay deliverable and removable.
    if held is None and not remove and not valid_id(ident):
        return _refuse(args, out, "sp-bad-scalar", "a milestone id is one word of letters, "
                       "digits, `.`, `_` and `-`, starting with a letter or digit: it names a file")
    if remove and held is None:
        refusal = unknown("milestone", ident, cfg)
        out.emit(args.json, refusal, f"error: {refusal['message']}")
        return 2
    element = valid_id(ident)
    if not element and (why or "motive" in given or "text" in given):
        return _refuse(args, out, "sp-milestone-id-format",
                       f"`{ident}` is an id of the old format, which no element can take: "
                       "create the milestone under a new id to give it `--motive`, `--text` "
                       "or `--why`")
    changes: dict = {}
    for key in ("name", "due", "owner", "delivered", "motive", "text"):
        if key not in given:
            continue
        value = given[key].strip()
        prose = key in ("motive", "text")
        if (not prose and scalar_break(value)) or has_email(value):
            return _refuse(args, out, "sp-bad-scalar", f"`--{key}` takes "
                           + ("text" if prose else "one line") + " with no e-mail")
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
    if why and (scalar_break(why) or has_email(why)):
        return _refuse(args, out, "sp-bad-scalar", "`--why` takes one line with no e-mail")
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    if expected is not None:    # a write that changes nothing is never pushed, so never re-read
        fetch_first(backend)
    writes = type(backend).update_element is not SpecBackend.update_element if element \
        else hasattr(backend, "update_config")
    if not writes:
        return _refuse(args, out, "sp-milestone-unsupported",
                       "only the git store holds a writable milestone: declare it in "
                       f"`specs.milestones` of {config_name(cfg.get('path'))}")
    if remove:
        listed = backend.list_specs("plans")
        batch = backend.read_specs([i["id"] for i in listed])
        citing = [str(i["id"]) for i in listed if ident in declared_milestones(
            (batch.get(str(i["id"])) or {}).get("frontmatter") or {})]
        if citing:
            return _refuse(args, out, "sp-milestone-in-use",
                           f"open specs still cite `{ident}`: {', '.join(citing)}", specs=citing)

    def edited(before: dict) -> dict:
        """`changes` over `before`, with a `--done-when` list keeping what was already done."""
        if "done_when" not in given:
            return changes
        done = {r["text"]: r["done"] for r in done_when(before.get("doneWhen"))}
        rows = done_when(given["done_when"])
        for row in rows:
            row["done"] = row["done"] or done.get(row["text"], False)
        return {**changes, "doneWhen": rows or None}

    said: dict = {"created": False, "replaced": {}}
    if element:
        at = activity.stamp(activity.now_utc())
        author, agent = backend.author(), is_agent_run()

        def write(current: dict | None, specs: dict):
            # Runs again over a newer view after a lost push: everything is read from it.
            listed = specs.get("milestones")
            if listed is None:
                listed = cfg["fileDeclared"].get("milestones")
            problem = declared_problem("milestones", listed)
            said.pop("declared", None)
            if problem:
                said["declared"] = problem
            listed = listed if isinstance(listed, list) else []
            dropped = [e for e in listed if _is_entry(e, ident)]
            entry = dropped[0] if dropped else None
            without = None if entry is None else \
                {**specs, "milestones": [e for e in listed if not _is_entry(e, ident)]}
            expect(current if current is not None else entry)
            if remove:
                if current is None and entry is None:
                    raise _gone(ident, cfg)
                return None, without
            said.pop("discarded", None)        # this runs again after a lost push
            before, item, replaced, listed_as = _element_edit(
                current, dropped, ident, edited, at=at, actor=author, agent=agent, why=why)
            if current is None and entry is not None and item == before:
                said.update(created=False, replaced=replaced)
                return None, None          # nothing changes: the entries stay where they are
            item, discarded = absorb(item, listed_as, at=at, actor=author, agent=agent)
            if discarded:
                said["discarded"] = discarded
                replaced = {**{k: v[0] for k, v in discarded.items()}, **replaced}
            said.update(created=before is None, replaced=replaced)
            return item, without

        backend.update_element("milestone", ident, write)
    else:
        def apply(specs: dict) -> dict:
            # A list the branch does not hold yet is seeded from the one in effect, never emptied.
            listed = specs.get("milestones")
            if listed is None:
                listed = cfg["fileDeclared"].get("milestones")
                listed = [] if listed is None else listed
            if not isinstance(listed, list):
                raise BackendRefusal({"ok": False, "code": "sp-milestone-malformed", "exit": 2,
                                      "message": declared_problem("milestones", listed)})
            entries = []
            for entry in listed:
                if not _is_entry(entry, ident):
                    entries.append(entry)
                    continue
                expect(entry)
                if not remove:
                    new = edited(entry)
                    said["replaced"] = {k: entry[k] for k, v in new.items()
                                        if entry.get(k) not in (None, v)}
                    entries.append({k: v for k, v in {**entry, **new}.items() if v is not None})
            if not any(_is_entry(e, ident) for e in listed):
                raise _gone(ident, cfg)
            return {**specs, "milestones": entries}

        backend.update_config(apply)
    if remove:
        linked, unread = _projects_linking(backend, root, ident)
        asked = _open_questions(backend, "milestone", ident)
        out.emit(args.json, {"ok": True, "removed": ident,
                             **({"openQuestions": asked} if asked else {}),
                             **({"declared": said["declared"]} if "declared" in said else {}),
                             **({"linkedBy": linked} if linked else {}),
                             **({"unreadableProjects": unread} if unread else {})},
                 f"milestone {ident}: removed"
                 + (f"\n  {asked} open question(s) or decision(s) still target it; a reply "
                    "with --reply still closes them" if asked else "")
                 + (f"\n  still linked by project(s): {', '.join(linked)}" if linked else "")
                 + (f"\n  projects not read: {', '.join(unread)}" if unread else ""))
        return 0
    item = next(m for m in load_config(root)["milestones"] if m["id"] == ident)
    item = {**item, "state": milestone_state(item)}
    out.emit(args.json, {"ok": True, "milestone": item, **said},
             "\n".join([_line("milestone", item)]
                       + (["  created"] if said["created"] else [])
                       + [f"  replaced {k}: {v}" for k, v in said["replaced"].items()]
                       + [f"  discarded from the list, {k}: {', '.join(map(str, v))}"
                          for k, v in said.get("discarded", {}).items()]
                       + ([f"  {said['declared']}"] if "declared" in said else [])))
    return 0


def fetch_first(backend) -> None:
    """One bounded fetch before judging what a write expects: a no-op write never meets the
    remote."""
    fetch = getattr(backend, "fetch_now", None)
    if fetch and not fetching_off():
        fetch()


def _gone(ident: str, cfg: dict) -> BackendRefusal:
    """The refusal for a milestone the newer view no longer has, whatever this clone read."""
    held = [m for m in cfg["milestones"] if m["id"] != ident]
    return BackendRefusal({**unknown("milestone", ident, {**cfg, "milestones": held}), "exit": 2})


def _projects_linking(backend, root: str, ident: str) -> tuple[list[str], list[str]]:
    """`(projects that link the milestone, project elements nobody could read)`."""
    from quenching.specs.commands.projects import read_projects   # it imports this module
    items, unreadable, _ = read_projects(backend, load_config(root))
    return [p["id"] for p in items if ident in links(p, "milestones")], unreadable


def _open_questions(backend, kind: str, ident: str) -> int:
    """How many questions and decisions on one target wait for a person; 0 for a store that
    holds no notes, or could not give them: the removal is already written."""
    from quenching.specs import notes
    try:
        every = notes.parse_notes(backend.read_log("notes"))
    except BackendRefusal:
        return 0
    unanswered = notes.open_ids(every)
    return sum(n["id"] in unanswered and notes.is_target(n, kind, ident) for n in every)


def _element_edit(current: dict | None, entries: list[dict], ident: str, edited, *, at: str,
                  actor: str | None, agent: bool, why: str | None):
    """`(before, item, replaced, leftover)` for a write of `ident` as an element, over its element
    or, with none, over its first `specs.milestones` entry; `leftover` are the entries the write
    still has to absorb."""
    listed_as = []
    for one in entries:
        clean = {k: v for k, v in one.items() if v not in (None, "", [])}
        clean["id"] = ident
        if "doneWhen" in clean:
            clean["doneWhen"] = done_when(clean["doneWhen"])
        listed_as.append(clean)
    before = current
    if before is None and listed_as:
        before, listed_as = listed_as[0], listed_as[1:]      # the one the list's reader reads
    item, replaced = revise(before or {"id": ident}, edited(before or {}), at=at, actor=actor,
                            agent=agent, why=why)
    return before, item, replaced, listed_as


def cmd_milestone_order(args, root: str, out: Emitter) -> int:
    """Order the milestones among themselves: the ids given come first, in that order, and every
    other one is left unordered. The whole list is one commit of the store; `--why` goes to the
    history of each milestone whose place changes."""
    args.field = "milestone"
    cfg = load_config(root)
    wanted = _ids([args.ids])
    why = (getattr(args, "why", None) or "").strip() or None
    if scalar_break(args.ids) or not wanted:
        return _refuse(args, out, "sp-bad-scalar", "`milestone-order` takes milestone ids on one "
                                                   "line, the first one first")
    if why and (scalar_break(why) or has_email(why)):
        return _refuse(args, out, "sp-bad-scalar", "`--why` takes one line with no e-mail")
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    if type(backend).update_elements is SpecBackend.update_elements:
        return _refuse(args, out, "sp-milestone-unsupported",
                       f"milestones are ordered only on the git store, which holds them as "
                       f"elements; `{backend.name}` cannot write one, and every read stays as "
                       "it is")
    if any(i.get("code") == "sp-store-read-refused" for i in cfg["planIssues"]):
        return _refuse(args, out, "sp-store-read-refused", "the store could not be read, so the "
                       "list of milestones is not whole and nothing was written")
    unread = [i["id"] for i in cfg["planIssues"] if i.get("code") == "sp-element-unreadable"]
    if unread:
        return _refuse(args, out, "sp-element-unreadable",
                       f"the element of milestone `{'`, `'.join(unread)}` could not be read, so "
                       "the order would be written around it: fix or remove it first",
                       ids=unread)
    known = {m["id"] for m in cfg["milestones"]}
    for ident in wanted:
        if ident not in known:
            refusal = unknown("milestone", ident, cfg)
            out.emit(args.json, refusal, f"error: {refusal['message']}")
            return 2
        if not valid_id(ident):
            return _refuse(args, out, "sp-milestone-id-format",
                           f"`{ident}` is an id of the old format, which no element can take, so "
                           "it cannot be ordered: create the milestone under a new id")
    at = activity.stamp(activity.now_utc())
    author, agent = backend.author(), is_agent_run()
    said: dict = {}
    expected = getattr(args, "expect_order", None)
    if expected is not None and not all(re.fullmatch(r"[^:]+:[0-9]+", p) for p in _ids([expected])):
        return _refuse(args, out, "sp-bad-scalar", "`--expect-order` takes `ID:N,...`, or nothing")

    def write(current: dict, specs: dict):
        # Runs again over a newer view after a lost push: everything is read from it.
        said.clear()
        held = specs.get("milestones")
        # What this clone read is stale by now: it stands in only where the newer view declares
        # nothing, and a value that is no list is never written over.
        listed = cfg["fileDeclared"].get("milestones") if held is None else held
        listed = [] if listed is None else listed
        problem = declared_problem("milestones", listed)
        if problem:
            said["declared"] = problem
        writable = isinstance(listed, list)
        listed = listed if writable else []
        if expected is not None and _places(current, listed) != sorted(_ids([expected])):
            raise _changed("the order of the milestones is not the one expected")
        items, kept = {}, list(listed)
        for place, ident in enumerate(wanted, 1):
            entries = [e for e in listed if _is_entry(e, ident)]
            if current.get(ident) is None and not entries:
                if not writable:
                    raise BackendRefusal({"ok": False, "code": "sp-milestone-malformed",
                                          "exit": 2, "message": f"`{ident}` has no element: "
                                          f"{problem}"})
                raise _gone(ident, cfg)
            _, item, _, leftover = _element_edit(
                current.get(ident), entries, ident, lambda before: {"order": place}, at=at,
                actor=author, agent=agent, why=why)
            items[ident], discarded = absorb(item, leftover, at=at, actor=author, agent=agent)
            if discarded:
                said.setdefault("discarded", {})[ident] = discarded
            kept = [e for e in kept if not _is_entry(e, ident)]
        for ident, element in current.items():
            if ident not in items and element.get("order") is not None:
                items[ident] = revise(element, {"order": None}, at=at, actor=author, agent=agent,
                                      why=why)[0]
                said.setdefault("cleared", []).append(ident)
        kept = [{k: v for k, v in e.items() if k != "order"} if isinstance(e, dict) else e
                for e in kept]
        return items, ({**specs, "milestones": kept} if kept != listed else None)

    backend.update_elements("milestone", write, "milestone order")
    held = {m["id"]: m for m in load_config(root)["milestones"]}
    order = [{"id": i, "order": held[i].get("order"), "motive": held[i].get("motive")}
             for i in wanted]
    out.emit(args.json, {"ok": True, "order": order, "cleared": sorted(said.get("cleared", [])),
                         **{k: said[k] for k in ("discarded", "declared") if said.get(k)}},
             "\n".join(["milestones in order:"]
                       + [f"  {r['order']}. {r['id']}"
                          + (f" — {r['motive']}" if r["motive"] else "") for r in order]
                       + ([f"  {said['declared']}"] if "declared" in said else [])))
    return 0


def _places(elements: dict, listed: list) -> list[str]:
    """`id:order` of every ordered milestone, the element winning over its list entry."""
    held: dict = {}
    for entry in listed:
        if isinstance(entry, dict):
            held.setdefault(str(entry.get("id", "")).strip(), entry)
    held.update({ident: element for ident, element in elements.items() if element is not None})
    return sorted(f"{ident}:{one['order']}" for ident, one in held.items() if one.get("order"))


def _changed(what: str) -> BackendRefusal:
    return BackendRefusal({"ok": False, "code": "sp-milestone-changed", "exit": 2,
                           "message": f"{what}: someone wrote it first, and nothing was written"})


def _is_entry(entry, ident: str) -> bool:
    return isinstance(entry, dict) and str(entry.get("id", "")).strip() == ident

"""`projects` and `project-set` — the store's projects (`quenching.specs.projects`).

`projects` lists them or, given an id, shows one with everything its links reach. `project-set`
creates or edits one project, writing the store element with its history."""
from __future__ import annotations

from quenching.specs import activity
from quenching.specs.areas import resolve_person
from quenching.specs.backends import open_backend
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.commands.output import Emitter
from quenching.specs.commands.plan import _emit_json, _ids, fetch_first, scope_steps, scope_view, unknown
from quenching.specs.config import load_config
from quenching.specs.directory import resolve_actor
from quenching.specs.elements import absorb, declared_problem, render, revise, valid_id
from quenching.specs.milestone_scope import ScopeIndex, read_infos
from quenching.specs.okrs import printable, writable
from quenching.specs.parse.epics import presentation_level
from quenching.specs.parse.fields import has_email, scalar_break
from quenching.specs.projects import LINKS, STATES, links, problems, with_elements
from quenching.specs.roles import is_agent_run
from quenching.specs.steps import HOLDING, said

_SET_FLAGS = ("name", "goal", "owner", "state", "text")
_LINK_FLAGS = ("add", "remove", "add_milestones", "remove_milestones")


def _refusal(code: str, message: str, **extra) -> dict:
    return {"ok": False, "code": code, "exit": 2, "message": message, **extra}


def read_projects(backend, cfg: dict) -> tuple[list[dict], list[str], bool]:
    """`(projects, unreadable ids, short)`; a store that holds no elements has the list alone.
    `short`: the git store could not give something, which `storeRead` says."""
    read = getattr(backend, "read_elements", None)     # never raises; only the git store has it
    held, unreadable = read("project") if read else ([], [])
    short = bool(read) and bool(backend.read_refusal or backend.element_refusals.get("project"))
    return with_elements(cfg["projects"], held), unreadable, short


def unknown_project(ident: str, items: list[dict], unread: bool) -> dict:
    known = [p["id"] for p in items]
    ident = printable(ident)
    why = ("could not be read from the store (see `storeRead` or `cq specs doctor`), so it may "
           "exist and nothing was written") if unread else "is no project of the store"
    return _refusal("sp-unknown-project", f"`{ident}` {why} (known: {', '.join(known) or 'none'})",
                    given=ident, known=known)


def composite_ids(backend, ids: list[str]) -> set[str]:
    """Those of `ids` a project links as epics: the declared epics and the features."""
    batch = backend.read_specs([int(i) if i.isdigit() else i for i in ids])
    return {i for i in ids
            if batch.get(i) and presentation_level(batch[i]) in ("epic", "feature")}


def find_project(backend, cfg: dict, ident: str) -> tuple[dict | None, dict | None]:
    """`(project, None)`, or `(None, refusal)` for one that is unknown or could not be read."""
    items, unreadable, short = read_projects(backend, cfg)
    item = next((p for p in items if p["id"] == ident), None)
    if item is None:
        return None, unknown_project(ident, items, short or ident in unreadable)
    return item, None


def _line(item: dict) -> str:
    return (f"{item['id']}  [{item['state']}]  owner: {item.get('owner') or '—'}  "
            f"{item.get('name') or ''}")


def _links_line(item: dict) -> str:
    return "  " + " · ".join(f"{key}: {', '.join(links(item, key)) or '—'}" for key in LINKS)


def cmd_projects(args, root: str, out: Emitter) -> int:
    """Every project, or one with the specs its links reach."""
    cfg = load_config(root)
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    items, unreadable, short = read_projects(backend, cfg)
    extra = {"unreadable": unreadable} if unreadable else {}
    ident = getattr(args, "project", None)
    if not ident:
        obj = {"ok": True, "count": len(items), "projects": items, **extra}
        if args.json:
            return _emit_json(obj, "projectList", args)
        print("\n".join(_line(p) for p in items)
              or ("no project could be read" if short or unreadable
                  else "no projects — `cq specs project-set`"))
        return 0
    item = next((p for p in items if p["id"] == ident), None)
    if item is None:
        return out.emit_err(args.json,
                            unknown_project(ident, items, short or ident in unreadable))
    infos = read_infos(backend)
    index = ScopeIndex(infos, cfg)
    scope = index.of_project(item)
    view = scope_view(backend, root, cfg, infos, index, scope)
    declared = {m["id"] for m in cfg["milestones"]}
    reasons: dict[str, int] = {}
    for row in view["specs"]:
        if row["story"]:
            reasons[row["via"]] = reasons.get(row["via"], 0) + 1
    obj = {"ok": True, "project": item, **view, "reasons": reasons,
           "unresolved": sorted(index.unresolved_of(item)), "foreign": index.foreign(scope),
           "unresolvedMilestones": [m for m in links(item, "milestones") if m not in declared],
           **scope_steps(backend, scope, links(item, "milestones"), [ident]),
           **extra}
    if args.json:
        return _emit_json(obj, "projectDetail", args)
    from quenching.specs.effort import totals_text
    totals = view["totals"]
    lines = [_line(item), _links_line(item),
             f"  stories: {totals['total']} · done {totals['done']} · missing "
             f"{totals['remaining']} · blocked {totals['blocked']}"
             + "".join(f" · {via} {n}" for via, n in sorted(reasons.items())),
             totals_text(view["effort"])]
    lines += [f"  {r['id']}  {r['title'][:50]}  [{r['phase']} · {r['stage']}]  "
              f"({r['via'] + (' of ' + str(r['because']) if r['because'] else '')})"
              + (" · done" if r["done"] else "") for r in view["specs"]]
    lines += [f"  waits for {said(row)}" for row in obj.get("steps", ()) if row["state"] in HOLDING]
    for key, label in (("unresolved", "not in the store"),
                       ("foreign", "in another repository, not counted"),
                       ("unresolvedMilestones", "milestones not read or not declared")):
        if obj[key]:
            lines.append(f"  {label}: {', '.join(obj[key])}")
    print("\n".join(lines))
    return 0


def _is_entry(entry, ident: str) -> bool:
    return isinstance(entry, dict) and str(entry.get("id", "")).strip() == ident


def project_change(backend, cfg: dict, ident: str, said: dict, *, given: dict, asked: dict,
                   composites: set, why: str | None, at: str, create: bool = True):
    """The `change(current, specs)` a store write applies to one project: `given` fields and the
    `asked` link lists over the view being written. `said` gets what happened. It runs again over
    a newer view after a lost push; `create=False` refuses a project that view no longer holds."""
    def linked(before: dict) -> dict:
        """The link lists the `--add`/`--remove` flags change, over the view being written."""
        now = {key: links(before, key) for key in LINKS}
        gone = set(asked.get("remove", []))
        epics, specs = ([i for i in now[k] if i not in gone] for k in ("epics", "specs"))
        for ident_ in asked.get("add", []):
            if ident_ not in epics and ident_ not in specs:
                (epics if ident_ in composites else specs).append(ident_)
        gone = set(asked.get("remove_milestones", []))
        milestones = [m for m in now["milestones"] if m not in gone]
        milestones += [m for m in asked.get("add_milestones", []) if m not in milestones]
        return {key: value or None
                for key, value in (("epics", epics), ("milestones", milestones),
                                   ("specs", specs)) if value != now[key]}

    def write(current: dict | None, specs: dict):
        # Runs again over a newer view after a lost push: everything is read from it.
        # The repository file stands in only for a key the store does not declare: a value that
        # is no list is left as it is, never written over.
        listed = specs.get("projects")
        listed = cfg["fileDeclared"].get("projects") if listed is None else listed
        said.pop("declared", None)         # this runs again after a lost push
        problem = declared_problem("projects", listed)
        if problem:
            said["declared"] = problem
        listed = listed if isinstance(listed, list) else []
        dropped = [e for e in listed if _is_entry(e, ident)]
        without = {**specs, "projects": [e for e in listed if not _is_entry(e, ident)]}
        listed_as = [{**{k: v for k, v in e.items() if v not in (None, "", [])}, "id": ident}
                     for e in dropped]
        moved = current is None and bool(dropped)
        if current is None and not dropped and not create:
            raise BackendRefusal(unknown_project(ident, [], False))
        before = current or (dict(listed_as[0]) if moved else {"id": ident})
        held = {*links(before, "epics"), *links(before, "specs")}
        stray = [i for i in asked.get("remove", []) if i not in held]
        stray += [m for m in asked.get("remove_milestones", [])
                  if m not in links(before, "milestones")]
        if stray:
            raise BackendRefusal(_refusal(
                "sp-not-linked", f"project `{ident}` does not link "
                f"`{printable(', '.join(stray))}`: nothing was written", given=stray))
        changes = {k: given[k] or None for k in _SET_FLAGS if k in given}
        changes.update(linked(before))
        if current is None and not before.get("state"):
            changes.setdefault("state", "active")
        missing, wrong = problems({**before, **changes})
        if missing or wrong:
            said_ = [f"missing {', '.join(f'`{m}`' for m in missing)}"] if missing else []
            raise BackendRefusal(_refusal(
                "sp-project-invalid", f"project `{ident}` was not written: "
                f"{'; '.join(said_ + wrong)}", missing=missing))
        item, replaced = revise(before, changes, at=at, actor=backend.author(),
                                agent=is_agent_run(), why=why)
        said.pop("discarded", None)        # this runs again after a lost push
        if moved and item == listed_as[0]:
            said.update(created=False, replaced=replaced, item=item)
            return None, None              # nothing changes: the entries stay where they are
        item, discarded = absorb(item, listed_as[1:] if current is None else listed_as,
                                 at=at, actor=backend.author(), agent=is_agent_run())
        if discarded:
            said["discarded"] = discarded
            replaced = {**{k: v[0] for k, v in discarded.items()}, **replaced}
        if not writable(render(item)):     # a value kept from the list, not one given now
            raise BackendRefusal(_refusal("sp-project-invalid", f"project `{ident}` was not "
                                          "written: a stored value holds a lone surrogate"))
        said.update(created=current is None and not dropped, replaced=replaced, item=item)
        return item, without if dropped else None

    return write


def cmd_project_set(args, root: str, out: Emitter) -> int:
    """Create or edit one project; no flag reads it. A blank `--goal`, `--owner` or `--text`
    clears that field. `--add`/`--remove` take spec ids: an epic or a feature is linked as an
    epic, any other as a loose spec. `--add-milestones`/`--remove-milestones` take milestone ids."""
    ident = args.project.strip()
    cfg = load_config(root)
    given = {k: getattr(args, k, None) for k in _SET_FLAGS}
    given = {k: v.strip() for k, v in given.items() if v is not None}
    lists = {k: getattr(args, k, None) for k in _LINK_FLAGS}
    asked = {k: [i.removeprefix("#") for i in _ids(v)] for k, v in lists.items() if v is not None}
    why = (getattr(args, "why", None) or "").strip() or None
    if why and not given and not asked:
        return out.emit_err(args.json, _refusal("sp-scope-conflict",
                            "--why explains a change: give the field that changes"))
    if not given and not asked:
        args.contract = None
        return cmd_projects(args, root, out)
    typed = [*given.items(), ("why", why or ""),
             *((k, v) for k, values in asked.items() for v in values)]
    bad = [k for k, v in typed if not writable(v)]
    if bad:
        return out.emit_err(args.json, _refusal("sp-project-invalid",
                            f"`--{bad[0]}` holds a lone surrogate, which is no text"))
    if not valid_id(ident):
        return out.emit_err(args.json, _refusal("sp-bad-scalar", "a project id is one word "
                            "of letters, digits, `.`, `_` and `-`: it names a file"))
    bad = [k for k in ("name", "owner") if k in given and scalar_break(given[k])]
    if bad or (why and (scalar_break(why) or has_email(why))):
        return out.emit_err(args.json, _refusal("sp-bad-scalar", "`--name`, `--owner` and "
                            "`--why` take one line, `--why` with no e-mail"))
    if given.get("state") not in (None, *STATES):
        return out.emit_err(args.json, _refusal("sp-project-invalid",
                            f"`state` is one of {', '.join(STATES)}"))
    if given.get("owner") and cfg["people"]:
        actor = resolve_actor(root, cfg)["actor"] if given["owner"] == "@me" else None
        person = resolve_person(given["owner"], cfg["people"], actor)
        if person not in {p["id"] for p in cfg["people"]}:
            return out.emit_err(args.json, _refusal("sp-unknown-person",
                                f"`{printable(given['owner'])}` is no person of `specs.people`",
                                given=given["owner"]))
        given["owner"] = person
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    if asked.get("add_milestones"):
        fetch_first(backend)
        cfg = load_config(root)
    known = {m["id"] for m in cfg["milestones"]}
    for milestone in asked.get("add_milestones", []):
        if milestone not in known:
            refusal = unknown("milestone", milestone, cfg)
            return out.emit_err(args.json, {**refusal, "exit": 2})
    composites: set[str] = set()
    if asked.get("add"):
        held = {str(s["id"]) for s in backend.list_specs(None)}
        missing = [i for i in asked["add"] if i not in held]
        if missing:
            return out.emit_err(args.json, _refusal("sp-not-found",
                                f"no spec `{printable(', '.join(missing))}` in this store",
                                given=missing))
        composites = composite_ids(backend, asked["add"])
    said: dict = {}
    write = project_change(backend, cfg, ident, said, given=given, asked=asked,
                           composites=composites, why=why, at=activity.stamp(activity.now_utc()))
    backend.update_element("project", ident, write)
    item = with_elements([], [said.pop("item")])[0]
    obj = {"ok": True, "project": item, **said}
    out.emit(args.json, obj,
             "\n".join([_line(item), _links_line(item)]
                       + [f"  replaced {k}: {v}" for k, v in said["replaced"].items()]
                       + [f"  discarded from the list, {k}: {', '.join(map(str, v))}"
                          for k, v in said.get("discarded", {}).items()]
                       + ([f"  {said['declared']}"] if "declared" in said else [])))
    return 0

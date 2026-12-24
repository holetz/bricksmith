"""`steps` and `step-set` — the store's human steps (`quenching.specs.steps`).

`steps` lists them or shows one. `step-set` creates, edits, confirms, closes or reopens one. An
agent run only proposes: what takes a spec off a step, or confirms, closes or changes one a person
stands behind takes a person, or their literal word in this conversation (`--by human-in-context`)."""
from __future__ import annotations

import sys

from quenching.specs import activity, iterations
from quenching.specs import steps as model
from quenching.specs.areas import resolve_person
from quenching.specs.backends import open_backend
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.commands.output import Emitter
from quenching.specs.commands.plan import _emit_json, _ids, fetch_first, unknown
from quenching.specs.commands.projects import read_projects, unknown_project
from quenching.specs.config import load_config
from quenching.specs.directory import resolve_actor
from quenching.specs.elements import element_path, revise, valid_id
from quenching.specs.okrs import printable, writable
from quenching.specs.projects import links
from quenching.specs.roles import is_agent_run

_SET_FLAGS = ("name", "owner", "due")
_LINK_FLAGS = {"add": "specs", "add_milestones": "milestones", "add_projects": "projects",
               "remove": "specs", "remove_milestones": "milestones", "remove_projects": "projects"}
_MOVES = ("confirm", "done", "drop", "reopen")


def _refusal(code: str, message: str, **extra) -> dict:
    return {"ok": False, "code": code, "exit": 2, "message": message, **extra}


def read_steps(backend) -> tuple[list[dict], list[str], bool]:
    """`(steps with their state, unreadable ids, short)`; `short`: the store could not give
    something, which `storeRead` says. A store that is not git holds none."""
    read = getattr(backend, "read_elements", None)
    held, unreadable = read("step") if read else ([], [])
    refused = backend.element_refusals.get("step") if read else None
    short = bool(read) and bool(backend.read_refusal or refused)
    if read:     # what `unread_note` says: the ids of the files left out, `[]` for all of them
        lost = sorted({*unreadable, *(refused or {}).get("ids", ())})
        backend.steps_unread = lost if lost or refused else None
    return model.with_state(held), unreadable, short


def unread_note(backend, as_json: bool) -> dict:
    """`{stepsUnread}` off the last read of the steps, or `{}`: a step nobody can read holds
    nothing, since nobody can tell whom it held, so it is said. In text it goes to stderr."""
    lost = getattr(backend, "steps_unread", None)
    if lost is None:
        return {}
    files = [element_path("step", i) for i in lost] or ["specs/artifacts/_steps/"]
    message = (f"{', '.join(map(printable, files))} on the store branch could not be read, so it "
               "holds nothing — run `cq specs doctor`")
    if not as_json:
        print(f"warning: {message}", file=sys.stderr)
    return {"stepsUnread": {"files": files, "message": message}}


def holding_waits(root: str, waits: dict[str, list[dict]], snap: dict | None = None) -> dict:
    """`waits` less the specs under a LIVE reservation of this machine: only a build under way goes
    on. A reservation that lapsed, or cannot be read, exempts nothing."""
    if not waits:
        return waits
    from quenching.specs import claims
    try:
        snap = snap or claims.snapshot(root)
        building = {k for k in waits
                    if (held := claims.reading(snap, k)) and held["mine"] and held["live"]}
    except Exception:  # noqa: BLE001 — whatever stops the read, the step holds
        return waits
    return {k: v for k, v in waits.items() if k not in building}


def unheld(backend, root: str, items: list[dict], snap: dict | None = None) -> tuple[list, dict]:
    """The ready members of a composition that no step holds back, and `{spec: steps}` of each one
    a step names."""
    if not items:
        return items, {}
    waits = waits_by_spec(backend, {str(i["spec"]): i["member"] for i in items if i["member"]})
    held = holding_waits(root, waits, snap)
    return [i for i in items if str(i["spec"]) not in held], waits


def reader(backend):
    """`read(ids)` over the store for `steps.reach`: a composite's stories are its reach."""
    def read(ids: list[str]) -> dict:
        numbers = [int(i) if i.isdigit() else i for i in ids]
        return backend.read_specs(numbers) if numbers else {}
    return read


def steps_of(backend, spec) -> list[dict]:
    """Every step linked to one spec, itself or through a composite, closed ones included."""
    items = read_steps(backend)[0]
    return model.by_spec(items, reader(backend)).get(str(spec), []) if items else []


def waits_of(backend, spec) -> list[dict]:
    """The steps nobody has closed that hold one spec, as `brief` rows."""
    return [model.brief(i) for i in model.holding(steps_of(backend, spec))]


def waits_by_spec(backend, infos: dict[str, dict]) -> dict[str, list[dict]]:
    """`{spec id: the open steps it waits for}` over documents the caller read; a composite outside
    `infos` is read."""
    items = model.holding(read_steps(backend)[0])
    if not items:
        return {}
    more = reader(backend)

    def read(ids: list[str]) -> dict:
        return {**{i: infos[i] for i in ids if i in infos}, **more([i for i in ids if i not in infos])}

    return {spec: [model.brief(i) for i in found]
            for spec, found in model.by_spec(items, read).items()}


def _line(item: dict) -> str:
    frees = " · ".join(f"{key}: {', '.join(links(item, key))}" for key in model.LINKS
                       if links(item, key))
    row = model.brief(item)
    closed = f"\n  {row['by']}, {row['date']}: {row['result']}" if "result" in row else ""
    return (f"{row['id']}  [{row['state']}]  {row['name']}  owner: {row['owner'] or '—'}  "
            f"due: {row['due'] or '—'}\n  {frees}{closed}")


def cmd_steps(args, root: str, out: Emitter) -> int:
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    items, unreadable, short = read_steps(backend)
    ident = getattr(args, "step", None)
    if ident:
        items = [i for i in items if i["id"] == ident]
        if not items:
            return out.emit_err(args.json, _unknown(ident, short or ident in unreadable))
    if getattr(args, "spec", None):
        wanted = str(args.spec).removeprefix("#")
        items = model.by_spec(items, reader(backend)).get(wanted, [])
    if getattr(args, "open", False):
        items = model.holding(items)
    items.sort(key=lambda i: (i["state"] not in model.HOLDING, model.due_of(i) or "9999", i["id"]))
    obj = {"ok": True, "count": len(items), "steps": items,
           **({"unreadable": unreadable} if unreadable else {})}
    if args.json:
        return _emit_json(obj, "stepList", args)
    print("\n".join(map(_line, items)) or ("no step could be read" if short or unreadable
                                           else "no steps — `cq specs step-set`"))
    return 0


def _unknown(ident: str, unread: bool) -> dict:
    why = "could not be read from the store, so it may exist" if unread \
        else "is no step of the store"
    return _refusal("sp-unknown-step", f"`{printable(ident)}` {why}", given=printable(ident))


def _unknown_link(backend, root: str, cfg: dict, asked: dict) -> dict | None:
    """The refusal of the first id to link that the store does not hold."""
    if asked.get("add"):
        held = {str(s["id"]) for s in backend.list_specs(None)}
        missing = [i for i in asked["add"] if i not in held]
        if missing:
            return _refusal("sp-not-found", f"no spec `{printable(', '.join(missing))}` in this "
                            "store", given=missing)
    if asked.get("add_milestones"):
        fetch_first(backend)
        cfg = load_config(root)
        for ident in asked["add_milestones"]:
            if ident not in {m["id"] for m in cfg["milestones"]}:
                return {**unknown("milestone", ident, cfg), "exit": 2}
    if asked.get("add_projects"):
        items, unreadable, short = read_projects(backend, cfg)
        for ident in asked["add_projects"]:
            if ident not in {p["id"] for p in items}:
                return unknown_project(ident, items, short or ident in unreadable)
    return None


def _change(ident: str, said: dict, *, given: dict, asked: dict, move: str | None, text: str | None,
            by_agent: bool, person: str | None, by: str | None, why: str | None):
    """The `change(current, specs)` the store runs, again over the newer view after a lost push."""
    def write(current: dict | None, specs: dict):
        before = current or {"id": ident}
        state = model.state_of(before) if current else None
        if by_agent and (move or state not in (None, "proposed") or "remove" in asked):
            raise BackendRefusal(_refusal(
                "sp-step-needs-person", f"step `{ident}` was not written: an agent proposes a step "
                "and edits one still proposed; what takes a spec off one, confirms, closes, reopens "
                "or changes any other is a person's, or their literal word here "
                "(`--by human-in-context`)", state=state))
        if move and current is None and move != "confirm":
            raise BackendRefusal(_unknown(ident, False))
        if move in ("done", "drop") and state in ("done", "dropped"):
            row = model.brief(before)
            raise BackendRefusal(_refusal(
                "sp-step-closed", f"step `{ident}` was closed by {row['by']} on {row['date']}: "
                "`--reopen` first", state=state))
        changes: dict = {k: v or None for k, v in given.items()}
        for flag, key in _LINK_FLAGS.items():
            if flag not in asked:
                continue
            now = list(changes.get(key, links(before, key)) or [])
            if flag.startswith("remove"):
                stray = [i for i in asked[flag] if i not in now]
                if stray:
                    raise BackendRefusal(_refusal(
                        "sp-not-linked", f"step `{ident}` does not link "
                        f"`{printable(', '.join(stray))}`: nothing was written", given=stray))
                now = [i for i in now if i not in asked[flag]]
            else:
                now += [i for i in asked[flag] if i not in now]
            changes[key] = now or None
        if current is None and by_agent:
            changes["proposed"] = True
        if move:
            changes["proposed"] = None
            changes["closed"] = None if move in ("confirm", "reopen") else {
                "outcome": "dropped" if move == "drop" else "done", "by": person,
                "date": iterations.today(), "result": text, **({"via": by} if by else {})}
            if move == "confirm" and before.get("closed"):
                del changes["closed"]
        missing, wrong = model.problems({**before, **changes})
        if missing or wrong:
            parts = [f"missing {', '.join(f'`{m}`' for m in missing)}"] if missing else []
            raise BackendRefusal(_refusal("sp-step-invalid", f"step `{ident}` was not written: "
                                          f"{'; '.join(parts + wrong)}", missing=missing))
        item, replaced = revise(before, changes, at=activity.stamp(activity.now_utc()),
                                actor=person, agent=is_agent_run(), why=why)
        said.update(created=current is None, replaced=replaced, item=item)
        return item, None

    return write


def cmd_step_set(args, root: str, out: Emitter) -> int:
    """Create or change one step; no flag reads it. A blank `--owner` or `--due` clears it."""
    ident = args.step.strip()
    given = {k: v.strip() for k in _SET_FLAGS if (v := getattr(args, k, None)) is not None}
    asked = {k: [i.removeprefix("#") for i in _ids(v)] for k in _LINK_FLAGS
             if (v := getattr(args, k, None)) is not None}
    moves = [m for m in _MOVES if getattr(args, m, None) not in (None, False)]
    why = (getattr(args, "why", None) or "").strip() or None
    by = getattr(args, "by", None)
    if not given and not asked and not moves:
        if why or by:
            return out.emit_err(args.json, _refusal("sp-scope-conflict", "`--why` and `--by` "
                                "explain a change: give what changes"))
        args.contract = args.spec = None
        args.open = False
        return cmd_steps(args, root, out)
    if len(moves) > 1:
        return out.emit_err(args.json, _refusal("sp-scope-conflict", "one of `--confirm`, "
                            "`--done`, `--drop` and `--reopen` at a time"))
    move = moves[0] if moves else None
    if not valid_id(ident):
        return out.emit_err(args.json, _refusal("sp-bad-scalar", "a step id is one word of "
                            "letters, digits, `.`, `_` and `-`: it names a file"))
    text = str(getattr(args, move)).strip() if move in ("done", "drop") else None
    if text is not None and (not text or (bad := model.line_problem(text, model.MAX_RESULT))):
        return out.emit_err(args.json, _refusal("sp-step-invalid", f"`--{move}` "
                            f"{bad if text else 'says in one line what came of it'}; nothing was "
                            "written"))
    if why and (bad := model.line_problem(why, model.MAX_RESULT)):
        return out.emit_err(args.json, _refusal("sp-bad-scalar", f"`--why` {bad}"))
    if any(not writable(i) for ids in asked.values() for i in ids):
        return out.emit_err(args.json, _refusal("sp-step-invalid", "a lone surrogate is no id"))
    cfg = load_config(root)
    actor = resolve_actor(root, cfg)["actor"] if cfg["people"] else None
    if given.get("owner") and cfg["people"]:
        person = resolve_person(given["owner"], cfg["people"], actor)
        if person not in {p["id"] for p in cfg["people"]}:
            return out.emit_err(args.json, _refusal("sp-unknown-person",
                                f"`{printable(given['owner'])}` is no person of `specs.people`",
                                given=printable(given["owner"])))
        given["owner"] = person
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    author = getattr(backend, "author", None)
    person = actor["id"] if actor else author() if author else None
    if move in ("done", "drop") and author and (person is None or (cfg["people"] and not actor)):
        return out.emit_err(args.json, _refusal("sp-step-no-person", "closing a step records who "
                            "did it, and no person matches this identity: `cq specs whoami`"))
    if refused := _unknown_link(backend, root, cfg, asked):
        return out.emit_err(args.json, refused)
    said: dict = {}
    by_agent = is_agent_run() and not by
    backend.update_element("step", ident, _change(
        ident, said, given=given, asked=asked, move=move, text=text, by_agent=by_agent,
        person=person, by=by, why=why))
    item = model.with_state([said.pop("item")])[0]
    out.emit(args.json, {"ok": True, "step": item, **said},
             "\n".join([_line(item)] + [f"  replaced {k}: {v}" for k, v in said["replaced"].items()]))
    return 0

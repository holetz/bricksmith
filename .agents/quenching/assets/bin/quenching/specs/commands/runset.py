"""The set a run executes for a declared epic or a milestone (spec 2759).

`next --epic <declared epic>` and `next --milestone <id>` share it: the stories the composition
(and, for a milestone, `dependsOn` and `after:`) reaches, in execution order — a dependency before
what asks for it, the `rank` order among free ones, a feature's stories in its own item order —
split into `ready` (startable now) and `leftOut`, each with why: `needs-design`, `needs-approval`,
`blocked` or `waiting`. Only an approved (or already executing) story runs, unless the caller
declares autonomy. Nothing here writes: it closes no epic and delivers no milestone."""
from __future__ import annotations

import json

from quenching.common.output import flag_value, shell_line
from quenching.specs import iterations
from quenching.specs.iterations import unread_milestone
from quenching.specs.commands.epic import pr_states
from quenching.specs.commands.output import Emitter
from quenching.specs.commands.steps import holding_waits, unread_note, waits_by_spec
from quenching.specs.completeness import derive
from quenching.specs.config import load_config
from quenching.specs.members import read_members
from quenching.specs.milestone_scope import ScopeIndex, read_infos
from quenching.specs.parse.deps import deps_of
from quenching.specs.parse.epics import (member_state, open_block, parse_items,
                                         presentation_level, still_open, unblock_command)
from quenching.specs.parse.refs import is_remote
from quenching.specs.parse.sections import ready_report
from quenching.specs.commands.effort import agent_history
from quenching.specs.schema import is_abandoned
from quenching.specs.service import order_front
from quenching.specs.steps import reach, said


def _descend(index: ScopeIndex, root: str) -> list[str]:
    """Every local spec below `root` in the composition, `root` excluded."""
    seen, queue = [], [root]
    while queue:
        for member in index.members.get(queue.pop(0), []):
            if member != root and member not in seen:
                seen.append(member)
                queue.append(member)
    return seen


def _ancestors(index: ScopeIndex, within: set[str]) -> dict[str, set[str]]:
    """Spec -> the composites of `within` that hold it, at any depth."""
    out: dict[str, set[str]] = {}
    for composite in within:
        if composite in index.members:
            for member in _descend(index, composite):
                out.setdefault(member, set()).add(composite)
    return out


def _holders(index: ScopeIndex, within: set[str]) -> set[str]:
    """The abandoned features outside `within` that hold a spec of it: no scope counts them, and
    their `dependsOn` still holds what they list."""
    return {c for c in index.members
            if c not in within and index.passes(c) and within.intersection(_descend(index, c))}


def block_holders(index: ScopeIndex) -> dict[str, str]:
    """`{spec: the composite whose open block holds it}`: every composite of the store that lists
    it, at any depth, by the walk a human step takes. No scope narrows it."""
    def read(ids: list[str]) -> dict:
        return {i: index.infos[i] for i in ids if i in index.infos}

    found: dict[str, str] = {}
    for holder in sorted(index.members):
        if open_block(index.infos[holder]) is not None:
            for key in reach([holder], read) - {holder}:
                if not index.moved(holder, key):
                    found.setdefault(key, holder)
    return found


def build_set(index: ScopeIndex, scope: dict[str, dict], cfg: dict, prs: dict[str, str],
              autonomous: bool, within: set[str], remote_open: list[str] = (),
              history=None, steps: dict[str, list[dict]] | None = None) -> dict:
    """`{order, ready, leftOut, remaining, cycle}` over the stories of `scope`
    (`{id: {via, because}}`). `within` names the specs whose composites order and hold the stories.
    `steps` is `{id: the human steps it waits for}`. Pure: `prs` carries the PR states the caller read."""
    day = iterations.today()
    reach = index if cfg.get("milestones") else None

    def state(key: str) -> str:
        return member_state(index.infos.get(key), prs.get(key), looked_up=True)

    stories = [k for k in scope
               if index.is_story(k) and state(k) not in ("done", "dropped", "missing")]
    above = _ancestors(index, within | _holders(index, within))
    keys = {info["id"]: key for key, info, _ in
            order_front([{**index.infos[k], "id": k} for k in stories], cfg, day, reach, history)}
    # A feature's stories take, in item order, the ranking slots its stories earned.
    for composite, members in index.members.items():
        if composite not in within or presentation_level(index.infos[composite]) != "feature":
            continue
        held = [m for m in dict.fromkeys(members) if m in keys]
        for member, key in zip(held, sorted(keys[m] for m in held)):
            keys[member] = key

    def deps(key: str) -> list[str]:
        found: list[str] = []
        for holder in (key, *sorted(above.get(key, ()))):
            if holder == key or not index.moved(holder, key):
                found += index.edges.get(holder, [])
        return [d for d in dict.fromkeys(found) if d != key and d not in above.get(key, ())]

    def units(dep: str) -> list[str] | None:
        """What `dep` still asks for, as stories; `[]` when satisfied, None when nothing in
        this run can satisfy it."""
        if dep not in index.infos:
            return None
        got = state(dep)
        if got == "done":
            return []
        if dep not in index.members:
            return [dep]
        if got != "open" or any(not t["checked"] for t in index.infos[dep]["tasks"]):
            return None
        return [m for m in _descend(index, dep)
                if m not in index.members and state(m) != "done"]

    # A composite's open block holds what it reaches, as a step linked to it does.
    asked = block_holders(index)
    left: dict[str, tuple[str, list[str]]] = {}
    candidates = []
    for k in stories:
        info, got = index.infos[k], state(k)
        approved = bool(info["frontmatter"].get("approved"))
        if got == "unmerged" or (got == "unverified" and info["phase"] == "archive"):
            left[k] = ("waiting", [])
        elif got in ("blocked", "unverified") or k in asked:
            left[k] = ("blocked", [])
        elif not (approved or info["stage"] == "executing" or autonomous):
            left[k] = ("needs-approval" if ready_report(info)["ok"] else "needs-design", [])
        elif steps and k in steps:
            left[k] = ("waiting", [])
        else:
            candidates.append(k)

    order: list[str] = []
    placed: set[str] = set()
    pending = sorted(candidates, key=lambda k: (index.infos[k]["stage"] != "executing", keys[k]))
    while True:
        free = next((k for k in pending
                     if all((u := units(d)) is not None and all(x in placed for x in u)
                            for d in deps(k))), None)
        if free is None:
            break
        pending.remove(free)
        order.append(free)
        placed.add(free)
    for k in pending:
        left[k] = ("waiting", [d for d in deps(k)
                               if units(d) is None or any(x not in placed for x in units(d))])
    stuck = {k: [d for d in v[1] if d in pending] for k, v in left.items() if k in pending}
    cycle = _cycle(stuck)

    def row(k: str) -> dict:
        info = index.infos[k]
        executing = info["stage"] == "executing"
        approved = bool(info["frontmatter"].get("approved"))
        return {"spec": k, "title": str(info["frontmatter"].get("title") or ""),
                "stage": info["stage"], "executing": executing, "approved": approved,
                "needsDevelop": not (approved or executing or ready_report(info)["ok"]),
                "priority": info["frontmatter"].get("priority") or None,
                "after": [u for d in deps(k) for u in units(d) or [] if u in placed],
                **scope[k]}

    rows = [row(k) for k in order]
    out = [{"spec": k, "title": str(index.infos[k]["frontmatter"].get("title") or ""),
            "reason": reason, "waitingOn": waiting, **scope[k]}
           for k, (reason, waiting) in sorted(left.items(), key=lambda kv: keys[kv[0]])]
    for row in out:
        _say_abandoned(index, above, row)
        held = row["spec"] if open_block(index.infos[row["spec"]]) is not None \
            else asked.get(row["spec"])
        if held is not None:
            row["why"] = (f"blocked: {open_block(index.infos[held])} — once answered: "
                          f"`{unblock_command(held)}`")
        if steps and row["spec"] in steps:
            row["waitsFor"] = steps[row["spec"]]
    out += [{"spec": ref, "title": "", "reason": "waiting", "waitingOn": [],
             "via": "epic", "because": ""} for ref in remote_open]
    return {"order": order, "ready": [r for r in rows if not r["after"]], "rows": rows,
            "leftOut": out, "remaining": len(stories) + len(remote_open), "cycle": cycle}


def _say_abandoned(index: ScopeIndex, above: dict[str, set[str]], row: dict) -> None:
    """A wait on an abandoned spec never ends by itself: `abandoned` names them, `exit` the way
    out. The row stays `waiting`."""
    def fm(key: str) -> dict:
        return (index.infos.get(key) or {}).get("frontmatter") or {}

    gone = [d for d in row["waitingOn"] if d in index.infos
            and is_abandoned(index.infos[d]["phase"], fm(d).get("outcome"))]
    if not gone:
        return
    ways = []
    for dep in gone:
        holders = [h for h in (row["spec"], *sorted(above.get(row["spec"], ())))
                   if dep in deps_of(fm(h))]
        ways.append(f"{dep} was abandoned: " + (
            " and ".join("`" + shell_line(["cq", "specs", "depends", "--spec", h,
                                           *flag_value("--remove", dep)]) + "`" for h in holders)
            if holders else f"remove the `after:` that asks for it"))
    row["abandoned"] = gone
    row["exit"] = "; ".join(ways) + " — depend on the spec that replaced it, if one did"


def _cycle(edges: dict[str, list[str]]) -> list[str] | None:
    from quenching.specs.parse.deps import find_cycle
    return find_cycle(edges) if edges else None


def _prs(index: ScopeIndex, within: set[str], root: str) -> dict[str, str]:
    """The PR states of every spec a delivery is judged on: the set, what it depends on, and the
    members of a composite it depends on. A spec left out of the lookup would read `unverified`."""
    wanted = set(within)
    for key in within | _holders(index, within):
        for dep in index.edges.get(key, []):
            wanted.update((dep, *_descend(index, dep)))
    return pr_states({k: index.infos[k] for k in wanted if k in index.infos}, root)


def _name_waits(built: dict, waits: dict[str, list[dict]]) -> None:
    """A row that runs although a step names it (this machine's build) says the step."""
    for row in built["rows"]:
        if row["spec"] in waits:
            row["waitsFor"] = waits[row["spec"]]


def epic_set(backend, epic_id: str, cfg: dict, root: str, autonomous: bool) -> dict:
    """`build_set` over everything a declared epic reaches, members of other repositories named
    as waiting."""
    index = ScopeIndex(read_infos(backend), cfg)
    below, passed = index.composition(epic_id)
    scope = {k: {"via": "epic", "because": epic_id} for k in below}
    remote = [str(i["spec"]) for k in (epic_id, *below) if k in index.infos
              for i in parse_items(index.infos[k]) if i["spec"] and is_remote(str(i["spec"]))]
    if remote:
        members, unreadable = read_members(backend, list(dict.fromkeys(remote)), root)
        states = pr_states(members, root)
        remote = [r for r in dict.fromkeys(remote)
                  if r in unreadable or not _settled(members.get(r), states.get(r))]
    within = {epic_id, *scope}
    waits = waits_by_spec(backend, index.infos)
    built = build_set(index, scope, cfg, _prs(index, within, root), autonomous, within, remote,
                      agent_history(backend), holding_waits(root, waits))
    _name_waits(built, waits)
    return _with_open(built, backend, index, epic_id, root)


def _settled(member: dict | None, pr_state: str | None) -> bool:
    """Delivered, or given up by someone's word."""
    got = member_state(member, pr_state, looked_up=True)
    return got == "done" or got == "dropped" and (
        str(member["frontmatter"].get("outcome", "")).strip() == "abandoned")


def _with_open(built: dict, backend, index: ScopeIndex, epic_id: str, root: str) -> dict:
    """What the epic is still open over (`still_open`) and the run set does not count: it is
    left out, with why. A composite whose stories are counted is already said by them."""
    info = index.infos[epic_id]
    keys = [str(i["spec"]) for i in parse_items(info) if i["spec"]]
    members, unreadable = read_members(backend, keys, root)
    derived = derive(backend, info, members, unreadable, root, pr_states(members, root))
    counted = {*built["order"], *(r["spec"] for r in built["leftOut"])}
    for row in still_open(derived):
        key = str(row["spec"] or row["label"])
        if key in counted or counted.intersection(_descend(index, key)):
            continue
        counted.add(key)
        built["leftOut"].append(
            {"spec": key, "title": row["title"], "waitingOn": [], "via": "epic",
             "reason": "waiting" if is_remote(key) or row["status"] == "unmerged" else "blocked",
             "because": "", "why": row.get("why") or f"spec {key} is {row['status']}"})
        built["remaining"] += 1
    return built


def milestone_set(backend, milestone: str, cfg: dict, root: str,
                  autonomous: bool) -> tuple[dict, bool]:
    """`(set, scoped)`: `scoped` is False when the milestone reaches no spec."""
    index = ScopeIndex(read_infos(backend), cfg)
    scope = index.of(milestone)
    waits = waits_by_spec(backend, index.infos)
    built = build_set(index, scope, cfg, _prs(index, set(scope), root), autonomous, set(scope),
                      history=agent_history(backend), steps=holding_waits(root, waits))
    _name_waits(built, waits)
    # A spec the scope cites and the store does not hold is work nothing here can run.
    missing = sorted(index.unresolved.get(milestone, ()))
    built["leftOut"] += [{"spec": m, "title": "", "reason": "blocked", "waitingOn": [],
                          "via": "dependency", "because": ""} for m in missing]
    built["remaining"] += len(missing)
    return built, bool(scope or missing)


def payload(built: dict, limit: int | None, offset: int | None) -> dict:
    """The `next --epic` shape over a built set: `ready` is paged, `order` and `leftOut` whole."""
    ready = built["ready"]
    start = offset or 0
    end = len(ready) if limit is None else start + limit
    shown = ready[start:end]
    return {"count": len(shown), "readyTotal": len(ready), "offset": start,
            "nextOffset": end if end < len(ready) else None,
            "remaining": built["remaining"], "finished": False,
            "cycle": built["cycle"], "order": built["order"], "ready": shown,
            "rows": built["rows"], "leftOut": built["leftOut"]}


def emit(args, out: Emitter, head: dict, built: dict, scoped: bool) -> int:
    obj = {"ok": True, **head, **payload(built, getattr(args, "limit", None),
                                          getattr(args, "offset", None))}
    obj["finished"] = not built["remaining"] and scoped
    if args.json:
        print(json.dumps(obj, indent=2, ensure_ascii=False))
        return 0
    name = next(f"{k} {v}" for k, v in head.items() if k in ("spec", "milestone"))
    print(f"{name}: {len(built['order'])} to run, {len(built['ready'])} ready now, "
          f"{len(built['leftOut'])} left out")
    for row in built["rows"]:
        print(f"  spec {row['spec']:<8} {row['title']}"
              + (f"  (after {', '.join(row['after'])})" if row["after"] else ""))
    for row in built["leftOut"]:
        print(f"  left out spec {row['spec']}: {row['reason']}"
              + (f" on {', '.join(row['waitingOn'])}" if row["waitingOn"] else "")
              + (f" for {'; '.join(map(said, row['waitsFor']))}" if row.get("waitsFor") else "")
              + (f" — {row['why'].removeprefix(row['reason'] + ': ')}" if "why" in row else "")
              + (f" — {row['exit']}" if "exit" in row else ""))
    return 0


def cmd_next_milestone(args, root: str, out: Emitter) -> int:
    """`next --milestone <id>` — what is left for that date, dependencies first."""
    from quenching.specs.backends import open_backend
    from quenching.specs.commands.read import _window
    cfg = load_config(root)
    if not any(m["id"] == args.milestone for m in cfg.get("milestones") or []):
        from quenching.specs.commands.plan import unknown
        message = unknown("milestone", args.milestone, cfg)["message"] \
            if unread_milestone(args.milestone, cfg) else \
            f"`{args.milestone}` is no milestone of `specs.milestones`"
        return out.emit_err(args.json, {"code": "sp-unknown-milestone", "exit": 2,
                                        "given": args.milestone, "message": message})
    if (getattr(args, "limit", None) or 1) < 1:
        return out.emit_err(args.json, {"code": "sp-bad-limit", "exit": 2,
                                        "message": "--limit takes a positive number"})
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    built, scoped = milestone_set(backend, args.milestone, cfg, root,
                                  getattr(args, "autonomous", False))
    return emit(args, out, {"milestone": args.milestone}, built, scoped)

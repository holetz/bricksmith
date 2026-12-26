"""`flow` and `forecast` — the flow metrics and the probabilistic forecast over the store's own
history (spec 754), read only. `capacity` left with the iterations (spec 2613).

`forecast --what-if` (spec 2791) changes the milestones and the queue in memory only — a new
demand is a milestone of hypothetical specs that exist for the length of the call — and no path
of it writes.

Each verb reads the store once (`forecast.read_store`: both phases and the activity feed), narrows
the history and the items by the effective `--team`/`--area` (`spec_scope`, spec 752), and
derives everything at read time against the UTC day. No hours: items and days. Below
`specs.flow.minSamples` every block says `insufficient-history` and carries no number.
`--contract management/v1` wraps the payload as `flow` or `forecast`."""
from __future__ import annotations

import json
import re

from quenching.specs import forecast as fc
from quenching.specs import iterations
from quenching.specs.backends import open_backend
from quenching.specs.commands.output import Emitter
from quenching.specs.config import load_config
from quenching.specs.contract import CONTRACTS, envelope
from quenching.specs.milestone_scope import ScopeIndex, content_key, store_index
from quenching.specs.parse.tasks import malformed_field, malformed_lines
from quenching.specs.selective import load_release_calendar


def _scope_args(args) -> dict:
    return {k: v.strip() for k in ("team", "area")
            if isinstance(v := getattr(args, k, None), str) and v.strip()}


def _read(args, root: str, out: Emitter):
    """`(ctx, exit)`: the store read once, the config, the policy and the day — or the exit of
    the refusal already emitted."""
    backend, err = open_backend(root)
    if err:
        return None, out.emit_err(args.json, err)
    if backend is None:
        return None, out.emit_err(args.json, {
            "code": "sp-flow-no-store", "exit": 2,
            "message": "this repository declares no specs store, so there is no history"})
    cfg = load_config(root)
    scope = _scope_args(args)
    store = fc.read_store(backend)
    policy = cfg["flow"]
    day = iterations.today()
    archived = [i for i in store["archived"]
                if fc.in_scope(i, cfg, scope.get("team"), scope.get("area"))]
    # The key holds all they are made from, so the forecast of each milestone reads them once.
    content = content_key(archived)
    rows, counts = backend.kept(
        "departures", content and (content, backend.events_key(), json.dumps(cfg, default=str)),
        lambda: fc.departures(archived, store["events"], cfg, policy["cycleStart"]))
    infos = {str(i["id"]): i for i in store["open"] + store["archived"]}
    return {"cfg": cfg, "backend": backend, "scope": scope, "store": store, "policy": policy,
            "day": day,
            "reach": store_index(backend, infos, cfg) if cfg.get("milestones") else None,
            "rows": rows, "hist": fc.history(rows, day, policy, counts),
            "archived": archived,
            "open": [i for i in store["open"]
                     if fc.in_scope(i, cfg, scope.get("team"), scope.get("area"))]}, 0


def _print_json(args, obj: dict, kind: str) -> int:
    name = getattr(args, "contract", None)
    print(json.dumps(envelope(obj, kind, name) if name in CONTRACTS else obj, indent=2,
                     ensure_ascii=False))
    return 0


def _head(ctx: dict) -> dict:
    return {"ok": True, "day": ctx["day"], "policy": ctx["policy"], "feed": ctx["store"]["feed"],
            **({"scope": ctx["scope"]} if ctx["scope"] else {}),
            "history": fc.public_history(ctx["hist"])}


def _history_line(hist: dict) -> str:
    if not hist["since"]:
        return "history: no departure recorded"
    return (f"history: {hist['departures']} done in {hist['days']}d "
            f"({hist['since']}..{hist['until']}, {hist['perDay']}/day, source "
            f"{hist['source'] or '—'}; {hist['abandoned']} abandoned, {hist['undated']} undated "
            f"left out)")


def _insufficient_line(block: dict) -> str:
    return f"insufficient history — {block['samples']} of the {block['minSamples']} samples " \
           f"needed; no number is drawn"


def _weeks(samples: list[int]) -> list[int]:
    """The departures of each whole week of the window, counted back from its last day."""
    full = len(samples) // 7
    tail = samples[len(samples) - full * 7:]
    return [sum(tail[i:i + 7]) for i in range(0, len(tail), 7)]


def _production_lines(prod: dict) -> list[str]:
    lead, waiting = prod["leadTime"], prod["awaiting"]
    if lead["status"] == "ok":
        pct, seg = lead["percentiles"], lead["segments"]
        parts = " · ".join(f"{name} {b['percentiles']['50']}d"
                           for name, b in seg.items() if b["percentiles"])
        lines = [f"  lead time to production ({lead['count']} released): {pct['85']}d at 85% · "
                 f"50% {pct['50']}d · 95% {pct['95']}d" + (f" — p50 by stretch: {parts}"
                                                           if parts else "")]
    else:
        lines = ["  lead time to production: " + _insufficient_line(lead)]
    lines.append(f"  awaiting production: {waiting['count']} done since the first release stamp"
                 + (f", the oldest {waiting['maxWaitDays']}d" if waiting["count"] else "")
                 + (f"; {prod['unreleased']} older without a stamp" if prod["unreleased"] else ""))
    lines += [f"    {str(r['id']):<8} {r['waitDays']:>4}d  {r['title'][:48]}"
              for r in waiting["specs"]]
    if "overAge" in prod:
        over = prod["overAge"]
        lines.append(f"  over age on integration: {over['count']} past {over['maxAgeDays']}d "
                     f"without `released`")
        lines += [f"    {str(r['id']):<8} {r['waitDays']:>4}d  {r['title'][:48]} — "
                  + (f"{r['decision']} ({r['decided'] or 'undated'})" if r["decision"]
                     else "undecided: include, revert or defer") for r in over["specs"]]
    if "nextRelease" in prod:
        lines.append(f"  next release: {prod['nextRelease']}"
                     + (" — due: no `released` since the last date of the cadence"
                        if prod["releaseDue"] else ""))
    return lines


def cmd_flow(args, root: str, out: Emitter) -> int:
    """Throughput of the window, the SLE (cycle-time percentiles from the configured start
    signal to the archive) and every open spec in progress aged against it."""
    calendar, err = load_release_calendar(root)
    if calendar is None:
        return out.emit_err(args.json, err)
    ctx, code = _read(args, root, out)
    if ctx is None:
        return code
    hist, policy = ctx["hist"], ctx["policy"]
    weeks = _weeks(hist["samples"])
    throughput = {"status": hist["status"], "departures": hist["departures"],
                  "days": hist["days"], "perDay": hist["perDay"], "perWeek": weeks}
    if hist["status"] == "ok" and weeks:
        throughput["weekPercentiles"] = {str(p): fc.percentile(weeks, 100 - p)
                                         for p in fc.PERCENTILES}
    sle = fc.sle(hist, policy)
    aged = fc.aging(ctx["open"], ctx["store"]["events"], sle, policy, ctx["day"], ctx["cfg"])
    prod = {**fc.production(ctx["archived"], ctx["store"]["events"], policy, ctx["day"]),
            **fc.integration_alert(calendar, ctx["archived"], ctx["store"], policy, ctx["day"])}
    obj = {**_head(ctx), "throughput": throughput, "sle": sle, "production": prod,
           "aging": {"count": len(aged),
                     "overSle": sum(1 for r in aged if r["flag"] == "over-sle"),
                     "specs": aged}}
    if args.json:
        return _print_json(args, obj, "flow")
    lines = [f"flow — {ctx['day']} (UTC)" + (f", scope {ctx['scope']}" if ctx["scope"] else ""),
             "  " + _history_line(hist)]
    if sle["status"] == "ok":
        pct = sle["percentiles"]
        lines.append(f"  SLE ({sle['cycleStart']} → archive, {sle['count']} done): "
                     f"{pct['85']}d at 85% · 50% {pct['50']}d · 95% {pct['95']}d")
    else:
        lines.append("  SLE: " + _insufficient_line(sle))
    lines += _production_lines(prod)
    lines.append(f"  aging WIP: {len(aged)} in progress, {obj['aging']['overSle']} over the SLE")
    for r in aged:
        lines.append(f"    {str(r['id']):<8} {r['ageDays']:>4}d  {r['flag']:<20} "
                     f"{r['title'][:48]}")
    print("\n".join(lines))
    return 0


# -- forecast -------------------------------------------------------------------- #
def _refuse(args, out: Emitter, code: str, message: str, **extra) -> int:
    out.emit(args.json, {"ok": False, "code": code, "message": message, **extra},
             f"error: {message}")
    return 2


def _day_arg(value) -> str | None:
    from quenching.specs.commands.fields import parse_field_date
    return parse_field_date(value.strip()) if isinstance(value, str) and value.strip() else None


def _reach(ctx: dict):
    """The scope index of the store: the one the queue built, or one for this question."""
    if ctx["reach"] is None:
        ctx["reach"] = ScopeIndex({str(i["id"]): i for i in
                                   ctx["store"]["open"] + ctx["store"]["archived"]}, ctx["cfg"])
    return ctx["reach"]


def _left(ctx: dict, keys) -> list:
    """The ids of the stories of `keys` still to do among the specs the question is scoped to."""
    reach = _reach(ctx)
    left = {k for k in keys if reach.is_story(k) and not reach.done(k)}
    return [i["id"] for i in ctx["open"] if str(i["id"]) in left]


def _epic_items(epic: dict, ctx: dict) -> dict:
    """The stories left in an epic's scope, the one a project that links it counts
    (`ScopeIndex.of_epic`); a member of another repository is `foreign`, one the store lacks
    `missing`."""
    reach = _reach(ctx)
    scope = reach.of_epic(epic["id"])
    return {"specs": _left(ctx, scope), "foreign": reach.foreign({str(epic["id"]), *scope}),
            "missing": sorted(reach.unresolved.get(f"epic:{epic['id']}", set()))}


def _queue(ctx: dict) -> list[dict]:
    """The scope's open front in `rank` order, each with its effective due (spec 758)."""
    from quenching.specs.service import order_front
    from quenching.specs.commands.effort import store_history
    ranked = order_front(ctx["open"], ctx["cfg"], ctx["day"], ctx["reach"],
                         store_history(ctx["store"]))
    return [{"id": info["id"], "title": (info.get("frontmatter") or {}).get("title", ""),
             "classOfService": service["classOfService"], "due": service["due"],
             "dueVia": service["dueVia"]} for _, info, service in ranked]


# -- what if ------------------------------------------------------------------- #
# The most specs one `add:` or `new=` may bring: the queue is simulated as far as it goes.
MAX_ADDED = 1000
_SCENARIO = {"order": re.compile(r"order=(?P<ids>[^=]+)"),
             "due": re.compile(r"due:(?P<id>[^=]+)=(?P<due>.+)"),
             "add": re.compile(r"add:(?P<id>[^=]+)=(?P<n>\d+)"),
             "new": re.compile(r"new=(?P<n>\d+)@(?P<due>.+)")}


def _scenario(args, ctx: dict, out: Emitter):
    """`(changes, exit)`: the `--what-if` items read and checked against the milestones of the
    store — `order` (the ids, or None), `due` and `add` by milestone, `new` as `{id: (n, due)}`
    (`new`, `new-2`, …) and `given`, the items as asked. An empty item changes nothing."""
    from quenching.specs.commands.plan import unknown
    cfg = ctx["cfg"]
    known = {m["id"]: m for m in cfg["milestones"]}
    given = [v.strip() for v in args.what_if if v and v.strip()]
    changes = {"order": None, "due": {}, "add": {}, "new": {}, "given": given}

    def bad(message: str, item: str):
        return None, _refuse(args, out, "sp-forecast-bad-scenario", message, given=item)

    def milestone(ident: str):
        if ident in known:
            return 0
        why = unknown("milestone", ident, cfg)
        return _refuse(args, out, why["code"], why["message"], given=ident)

    asked, total = [], 0
    for item in given:
        kind, found = next(((k, m) for k, p in _SCENARIO.items() if (m := p.fullmatch(item))),
                           (None, None))
        if not kind:
            return bad(f"`{item}` is no scenario item: order=A,B · due:M=YYYY-MM-DD · "
                       f"add:M=N · new=N@YYYY-MM-DD", item)
        if "due" in found.groupdict():
            due = _day_arg(found["due"])
            if not due:
                return bad(f"'{found['due']}' is not a real YYYY-MM-DD date", item)
        if "n" in found.groupdict():
            digits = found["n"].lstrip("0")       # `int` itself refuses thousands of digits
            count = int(digits or 0) if len(digits) <= len(str(MAX_ADDED)) else MAX_ADDED + 1
            if not 1 <= count <= MAX_ADDED:
                return bad(f"`{item[:80]}` takes 1..{MAX_ADDED} specs", item[:80])
            total += count
            if total > MAX_ADDED:
                return bad(f"the scenario brings more than {MAX_ADDED} specs in all", item[:80])
        if kind == "order":
            if changes["order"] is not None:
                return bad("one `order=` says the whole order", item)
            ids = [i.strip() for i in found["ids"].split(",") if i.strip()]
            if not ids or len(set(ids)) != len(ids):
                return bad(f"`{item}` takes milestone ids, each once, the first one first", item)
            changes["order"] = ids
        elif kind == "new":
            ident = "new" if not changes["new"] else f"new-{len(changes['new']) + 1}"
            if ident in known:
                return bad(f"a milestone is already called `{ident}`, the name `new=` takes",
                           item)
            changes["new"][ident] = (count, due)
        else:
            ident = found["id"].strip()
            if ident in changes[kind]:
                return bad(f"`{kind}:{ident}` is said twice", item)
            changes[kind][ident] = due if kind == "due" else count
            asked.append(ident)
    for ident in asked:
        if code := milestone(ident):
            return None, code
        if known[ident].get("delivered"):
            return bad(f"milestone `{ident}` is delivered, so nothing waits for it", ident)
    for ident in changes["order"] or []:
        if ident not in changes["new"] and (code := milestone(ident)):
            return None, code
    return changes, 0


def _imagined(ctx: dict, changes: dict) -> dict:
    """`ctx` as the scenario would leave it: the milestones reordered, redated and added, and the
    hypothetical specs in the open front. A copy: nothing read from the store is touched."""
    cfg, day = ctx["cfg"], ctx["day"]
    milestones = [dict(m) for m in cfg["milestones"]]
    milestones += [{"id": ident, "due": due, "delivered": None}
                   for ident, (_, due) in changes["new"].items()]
    for m in milestones:
        if m["id"] in changes["due"]:
            m["due"] = changes["due"][m["id"]]
        if changes["order"] is not None:
            m.pop("order", None)
            if m["id"] in changes["order"]:
                m["order"] = changes["order"].index(m["id"]) + 1
    counts = {**changes["add"], **{k: n for k, (n, _) in changes["new"].items()}}
    extra = [{"id": f"{ident}#{n}", "phase": "plans", "date": day, "stage": "captured",
              "tasks": [],
              "frontmatter": {"title": "what-if", "date": day, "milestones": [ident]}}
             for ident, count in counts.items() for n in range(1, count + 1)]
    store = {**ctx["store"], "open": ctx["store"]["open"] + extra}
    return {**ctx, "cfg": {**cfg, "milestones": milestones}, "store": store,
            "open": ctx["open"] + extra, "reach": None}


def _places(ctx: dict) -> tuple[list[dict], int]:
    """`(rows, base)`: every milestone not delivered that has something to do, at the place of its
    last spec in the queue, and the last dated place of that queue (what `--dues` draws to)."""
    _reach(ctx)      # before the queue: it orders by what a spec reaches through its composites
    queue = _queue(ctx)
    place = {it["id"]: n for n, it in enumerate(queue, 1)}
    rows = []
    for m in ctx["cfg"]["milestones"]:
        left = [] if m.get("delivered") else _left(ctx, _reach(ctx).of(m["id"]))
        if left:
            rows.append({"id": m["id"], "position": max(place[i] for i in left),
                         "items": len(left), "due": m.get("due")})
    rows.sort(key=lambda r: r["position"])
    return rows, max((n for n, it in enumerate(queue, 1) if it["due"]), default=0)


def _what_if(ctx: dict, changes: dict, *, seed, trials: int) -> dict:
    before, base = _places(ctx)
    after, _ = _places(_imagined(ctx, changes))
    block = fc.compare_queues(ctx["hist"], before, after, ctx["day"], base=base, seed=seed,
                              trials=trials)
    for row in block["milestones"]:
        if row["id"] in changes["new"]:
            row["new"] = True
    return {**block, "scenario": changes["given"]}


def _side_text(side: dict | None) -> str:
    if not side:
        return "—"
    chance = f", {round(side['probabilityByDue'] * 100)}% {side['risk']}" \
        if "probabilityByDue" in side else ""
    return f"#{side['position']} 85% by {side['p85']}{chance}"


def _what_if_lines(block: dict) -> list[str]:
    lines = [f"  assumption: {block['assumption']}"]
    for row in block["milestones"]:
        due = (row["after"] or row["before"])["due"]
        moved = f"{row['moved']:+d} place(s)" if row["moved"] else ""
        notes = [n for n in ("new" if row.get("new") else "", f"due {due}" if due else "", moved,
                             "situation changed" if row["riskChanged"] else "",
                             "worse" if row["worse"] else "") if n]
        lines.append(f"    {row['id']}: {_side_text(row['before'])} → {_side_text(row['after'])}"
                     + (f"  [{'; '.join(notes)}]" if notes else ""))
    if not block["milestones"]:
        lines.append("  no milestone with anything to do")
    return lines


def _target(args, ctx: dict, out: Emitter):
    """`(target, exit)`: what is forecast — `{kind, id?, items, specs?, due?, dueVia?, until?}`."""
    cfg, day = ctx["cfg"], ctx["day"]
    when = [k for k in ("items", "epic", "milestone", "project")
            if getattr(args, k, None) is not None]
    howmany = [k for k in ("by",) if getattr(args, k, None)]
    dues = bool(getattr(args, "dues", False))
    what_if = getattr(args, "what_if", None) is not None
    if len(when) + len(howmany) + int(dues) + int(what_if) != 1:
        return None, _refuse(args, out, "sp-forecast-target",
                             "name one question: --items N, --epic E, --milestone M or --project P "
                             "(when), --by D (how many), --dues, or --what-if")
    if what_if:
        if getattr(args, "due", None):
            return None, _refuse(args, out, "sp-forecast-target",
                                 "--what-if takes a date as `due:M=D` or `new=N@D`, not --due")
        changes, code = _scenario(args, ctx, out)
        if changes is None:
            return None, code
        return {"kind": "what-if", "changes": changes, "scenario": changes["given"]}, 0
    due = None
    if getattr(args, "due", None):
        due = _day_arg(args.due)
        if not due:
            return None, _refuse(args, out, "sp-bad-due",
                                 f"'{args.due}' is not a real YYYY-MM-DD date", given=args.due)
    if dues:
        return {"kind": "dues"}, 0
    if howmany:
        until = _day_arg(args.by)
        if not until:
            return None, _refuse(args, out, "sp-forecast-bad-date",
                                 f"'{args.by}' is not a real YYYY-MM-DD date", given=args.by)
        target = {"kind": "date", "until": until}
        if target["until"] <= day:
            return None, _refuse(args, out, "sp-forecast-bad-date",
                                 f"{target['until']} is not after today ({day} UTC)",
                                 until=target["until"])
        return target, 0
    kind = when[0]
    if kind == "items":
        if args.items < 0:
            return None, _refuse(args, out, "sp-forecast-target", "--items takes N >= 0")
        return {"kind": "items", "items": args.items, "due": due,
                "dueVia": "given" if due else None}, 0
    if kind == "milestone":
        ms = next((m for m in cfg["milestones"] if m["id"] == args.milestone), None)
        if ms is None:
            from quenching.specs.commands.plan import unknown
            why = unknown("milestone", args.milestone, cfg)["message"] \
                if iterations.unread_milestone(args.milestone, cfg) else \
                f"`{args.milestone}` is no milestone of `specs.milestones`"
            return None, _refuse(args, out, "sp-unknown-milestone", why,
                                 given=args.milestone)
        specs = _left(ctx, _reach(ctx).of(ms["id"]))
        return {"kind": "milestone", "id": ms["id"], "items": len(specs), "specs": specs,
                "due": due or ms.get("due"),
                "dueVia": "given" if due else "milestone" if ms.get("due") else None}, 0
    if kind == "project":
        from quenching.specs.commands.projects import find_project   # deferred: the import budget
        item, refusal = find_project(ctx["backend"], cfg, args.project)
        if item is None:
            return None, _refuse(args, out, refusal["code"], refusal["message"],
                                 given=refusal["given"], known=refusal["known"])
        scope = _reach(ctx).of_project(item)
        specs = _left(ctx, scope)
        return {"kind": "project", "id": item["id"], "items": len(specs), "specs": specs,
                "foreign": _reach(ctx).foreign(scope),
                "due": due, "dueVia": "given" if due else None}, 0
    epic = next((i for i in ctx["store"]["open"] + ctx["store"]["archived"]
                 if str(i["id"]) == str(args.epic).lstrip("#")), None)
    if epic is None:
        return None, _refuse(args, out, "sp-not-found", f"no spec `{args.epic}` in this store",
                             given=args.epic)
    members = _epic_items(epic, ctx)
    via = "given" if due else None
    if not due:
        from quenching.specs.service import effective_due
        found = effective_due(epic, cfg, day, ctx["reach"])
        due, via = found["due"], found["dueVia"]
    # A malformed line may name a member nobody can read: it is one more item to do.
    unread = malformed_field(epic)
    return {"kind": "epic", "id": epic["id"],
            "items": len(members["specs"]) + len(epic.get("malformed") or []), **members, **unread,
            "due": due, "dueVia": via}, 0


def _when_text(block: dict) -> list[str]:
    if block["status"] == fc.INSUFFICIENT:
        return ["  " + _insufficient_line(block)]
    if block["status"] == "done":
        return ["  nothing left to do"]
    pct = block["percentiles"]
    lines = [f"  {block['items']} item(s): 50% by {pct['50']['date']} · 85% by "
             f"{pct['85']['date']} · 95% by {pct['95']['date']}"]
    if block.get("due"):
        lines.append(f"  due {block['due']}: {round(block['probabilityByDue'] * 100)}% likely "
                     f"— {block['risk']}")
    return lines


def cmd_forecast(args, root: str, out: Emitter) -> int:
    """The Monte Carlo over the history's daily throughput: when N items, an epic, a
    milestone or a project are done (50/85/95), how many are done by a day,
    `--dues`, each open spec with a due forecast at its place in the `rank` queue, or
    `--what-if`, each milestone before and after a change that is not written."""
    trials = getattr(args, "trials", None)
    if trials is not None and not 1 <= trials <= fc.MAX_TRIALS:
        return _refuse(args, out, "sp-forecast-bad-trials",
                       f"--trials takes 1..{fc.MAX_TRIALS}", given=trials)
    ctx, code = _read(args, root, out)
    if ctx is None:
        return code
    target, code = _target(args, ctx, out)
    if target is None:
        return code
    hist, day, seed = ctx["hist"], ctx["day"], getattr(args, "seed", None)
    trials = trials or ctx["policy"]["trials"]
    changes = target.pop("changes", None)
    if target["kind"] == "what-if":
        block = _what_if(ctx, changes, seed=seed, trials=trials)
    elif target["kind"] == "dues":
        block = fc.due_risk(hist, _queue(ctx), day, seed=seed, trials=trials)
    elif target["kind"] == "date":
        block = fc.forecast_howmany(hist, target["until"], day, seed=seed, trials=trials)
    else:
        block = fc.forecast_when(hist, target["items"], day, due=target.get("due"), seed=seed,
                                 trials=trials)
        if target.get("dueVia") and "due" in block:
            block["dueVia"] = target["dueVia"]
    obj = {**_head(ctx), "target": target, "forecast": block}
    if args.json:
        return _print_json(args, obj, "forecast")
    name = target["kind"] + (f" {target['id']}" if target.get("id") else "")
    lines = [f"forecast — {name}, {day} (UTC)" +
             (f", scope {ctx['scope']}" if ctx["scope"] else ""), "  " + _history_line(hist)]
    if block["status"] == fc.INSUFFICIENT:
        lines.append("  " + _insufficient_line(block))
    elif target["kind"] == "what-if":
        lines += _what_if_lines(block)
    elif target["kind"] == "dues":
        lines.append(f"  assumption: {block['assumption']}")
        lines += [f"    #{r['position']:<3} {str(r['id']):<8} due {r['due']} "
                  f"({r['dueVia']}): 85% by {r['p85']} — "
                  f"{round(r['probabilityByDue'] * 100)}% {r['risk']}" for r in block["specs"]]
        if not block["specs"]:
            lines.append("  no open spec in scope has a due")
    elif target["kind"] == "date":
        pct = block["percentiles"]
        lines.append(f"  by {block['until']} ({block['days']}d): at least {pct['50']} at 50% · "
                     f"{pct['85']} at 85% · {pct['95']} at 95%")
    else:
        lines += _when_text(block)
    lines += [f"  {line}" for line in malformed_lines({"malformed": target.get("malformedTasks")})]
    print("\n".join(lines))
    return 0

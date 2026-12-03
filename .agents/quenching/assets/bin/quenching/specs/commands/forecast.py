"""`flow`, `forecast` and `capacity` — the flow metrics and the probabilistic forecast over the
store's own history (spec 754), read only.

Each verb reads the store once (`forecast.read_store`: both phases and the activity feed), narrows
the history and the items by the effective `--team`/`--area` (`spec_scope`, spec 752), and
derives everything at read time against the UTC day. No hours: items and days. Below
`specs.flow.minSamples` every block says `insufficient-history` and carries no number.
`--contract management/v1` wraps the payload as `flow`, `forecast` or `capacity`."""
from __future__ import annotations

import json

from quenching.specs import forecast as fc
from quenching.specs import iterations
from quenching.specs.backends import open_backend
from quenching.specs.commands.output import Emitter
from quenching.specs.config import load_config
from quenching.specs.contract import CONTRACTS, envelope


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
    rows, counts = fc.departures(archived, store["events"], cfg, policy["cycleStart"])
    return {"cfg": cfg, "scope": scope, "store": store, "policy": policy, "day": day,
            "rows": rows, "hist": fc.history(rows, day, policy, counts),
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


def cmd_flow(args, root: str, out: Emitter) -> int:
    """Throughput of the window, the SLE (cycle-time percentiles from the configured start
    signal to the archive) and every open spec in progress aged against it."""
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
    aged = fc.aging(ctx["open"], ctx["store"]["events"], sle, policy, ctx["day"])
    obj = {**_head(ctx), "throughput": throughput, "sle": sle,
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


def _epic_items(epic: dict, ctx: dict) -> dict:
    """The open members of an epic in this store: its `## Tasks` links and the specs whose
    `epic:` names it; a member of another repository is `foreign`, one the store lacks
    `missing`; archived members (done or abandoned) are not left to do."""
    from quenching.specs.parse.epics import parse_items
    open_by_id = {str(i["id"]): i for i in ctx["store"]["open"]}
    archived = {str(i["id"]) for i in ctx["store"]["archived"]}
    keys, foreign, missing = [], [], []
    for item in parse_items(epic):
        key = str(item.get("spec") or "")
        if not key or key == str(epic["id"]):
            continue
        if "#" in key:
            foreign.append(key)
        elif key in open_by_id:
            keys.append(key)
        elif key not in archived:
            missing.append(key)
    keys += [k for k, i in open_by_id.items() if k not in keys and k != str(epic["id"])
             and str((i.get("frontmatter") or {}).get("epic") or "").lstrip("#")
             == str(epic["id"])]
    scope = ctx["scope"]
    chosen = [open_by_id[k] for k in keys
              if fc.in_scope(open_by_id[k], ctx["cfg"], scope.get("team"), scope.get("area"))]
    return {"specs": [i["id"] for i in chosen], "foreign": foreign, "missing": missing}


def _queue(ctx: dict) -> list[dict]:
    """The scope's open front in `rank` order, each with its effective due (spec 758)."""
    from quenching.specs.service import rank_key, spec_service
    policy = ctx["cfg"]["classesOfService"]
    ranked = []
    for info in ctx["open"]:
        service = spec_service(info, ctx["cfg"], ctx["day"])
        key = rank_key(service, policy, (info.get("frontmatter") or {}).get("priority"),
                       info.get("date"), info["id"])
        ranked.append((key, info, service))
    ranked.sort(key=lambda r: r[0])
    return [{"id": info["id"], "title": (info.get("frontmatter") or {}).get("title", ""),
             "classOfService": service["classOfService"], "due": service["due"],
             "dueVia": service["dueVia"]} for _, info, service in ranked]


def _target(args, ctx: dict, out: Emitter):
    """`(target, exit)`: what is forecast — `{kind, id?, items, specs?, due?, dueVia?, until?}`."""
    cfg, day = ctx["cfg"], ctx["day"]
    when = [k for k in ("items", "epic", "milestone") if getattr(args, k, None) is not None]
    howmany = [k for k in ("by", "by_iteration") if getattr(args, k, None)]
    dues = bool(getattr(args, "dues", False))
    if len(when) + len(howmany) + int(dues) != 1:
        return None, _refuse(args, out, "sp-forecast-target",
                             "name one question: --items N, --epic E or --milestone M (when), "
                             "--by D or --by-iteration I (how many), or --dues")
    due = None
    if getattr(args, "due", None):
        due = _day_arg(args.due)
        if not due:
            return None, _refuse(args, out, "sp-bad-due",
                                 f"'{args.due}' is not a real YYYY-MM-DD date", given=args.due)
    if dues:
        return {"kind": "dues"}, 0
    if howmany:
        if howmany[0] == "by":
            until = _day_arg(args.by)
            if not until:
                return None, _refuse(args, out, "sp-forecast-bad-date",
                                     f"'{args.by}' is not a real YYYY-MM-DD date", given=args.by)
            target = {"kind": "date", "until": until}
        else:
            it = next((i for i in cfg["iterations"] if i["id"] == args.by_iteration), None)
            if it is None or not it.get("end"):
                return None, _refuse(args, out, "sp-unknown-iteration",
                                     f"`{args.by_iteration}` is no dated iteration of "
                                     f"`specs.iterations`", given=args.by_iteration)
            target = {"kind": "iteration", "id": it["id"], "until": it["end"]}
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
            return None, _refuse(args, out, "sp-unknown-milestone",
                                 f"`{args.milestone}` is no milestone of `specs.milestones`",
                                 given=args.milestone)
        from quenching.specs.iterations import spec_plan
        specs = [i["id"] for i in ctx["open"] if spec_plan(i, cfg, day)["milestone"] == ms["id"]]
        return {"kind": "milestone", "id": ms["id"], "items": len(specs), "specs": specs,
                "due": due or ms.get("due"),
                "dueVia": "given" if due else "milestone" if ms.get("due") else None}, 0
    epic = next((i for i in ctx["store"]["open"] + ctx["store"]["archived"]
                 if str(i["id"]) == str(args.epic).lstrip("#")), None)
    if epic is None:
        return None, _refuse(args, out, "sp-not-found", f"no spec `{args.epic}` in this store",
                             given=args.epic)
    members = _epic_items(epic, ctx)
    via = "given" if due else None
    if not due:
        from quenching.specs.service import effective_due
        found = effective_due(epic, cfg, day)
        due, via = found["due"], found["dueVia"]
    return {"kind": "epic", "id": epic["id"], "items": len(members["specs"]), **members,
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
    """The Monte Carlo over the history's daily throughput: when N items, an epic or a
    milestone are done (50/85/95), how many are done by a day or the end of an iteration, or
    `--dues`, each open spec with a due forecast at its place in the `rank` queue."""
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
    if target["kind"] == "dues":
        block = fc.due_risk(hist, _queue(ctx), day, seed=seed, trials=trials)
    elif target["kind"] in ("date", "iteration"):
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
    elif target["kind"] == "dues":
        lines.append(f"  assumption: {block['assumption']}")
        lines += [f"    #{r['position']:<3} {str(r['id']):<8} due {r['due']} "
                  f"({r['dueVia']}): 85% by {r['p85']} — "
                  f"{round(r['probabilityByDue'] * 100)}% {r['risk']}" for r in block["specs"]]
        if not block["specs"]:
            lines.append("  no open spec in scope has a due")
    elif target["kind"] in ("date", "iteration"):
        pct = block["percentiles"]
        lines.append(f"  by {block['until']} ({block['days']}d): at least {pct['50']} at 50% · "
                     f"{pct['85']} at 85% · {pct['95']} at 95%")
    else:
        lines += _when_text(block)
    print("\n".join(lines))
    return 0


# -- capacity -------------------------------------------------------------------- #
def _planned(it: dict, ctx: dict) -> list[dict]:
    """Every spec committed to the iteration, open or already archived, with its relative size
    (`job_size`, spec 758)."""
    from quenching.specs.iterations import spec_plan
    from quenching.specs.service import job_size
    rows = []
    for phase, infos in (("plans", ctx["store"]["open"]), ("archive", ctx["store"]["archived"])):
        for info in infos:
            if spec_plan(info, ctx["cfg"], ctx["day"])["iteration"] != it["id"]:
                continue
            fm = info.get("frontmatter") or {}
            size = job_size(fm)
            rows.append({"id": info["id"], "title": fm.get("title", ""),
                         "open": phase == "plans", "jobSize": size["jobSize"],
                         "jobSizeVia": size["jobSizeVia"]})
    return rows


def _capacity_text(c: dict) -> list[str]:
    load = c["load"]
    head = (f"  {c['iteration']} ({c['team'] or 'shared'}, {c['start']}..{c['end']}, "
            f"{c['state']}): {load['open']} open + {load['done']} done planned, jobSize "
            f"{load['openJobSize']} open of {load['jobSize']}")
    lines = [head]
    per = c["perIteration"]
    if per["count"]:
        lines.append(f"    delivered per past iteration ({per['count']}): {per['done']['50']} "
                     f"at 50% · jobSize {per['jobSize']['50']} at 50%")
    if c["verdict"] == fc.INSUFFICIENT:
        lines.append("    " + _insufficient_line(c["forecast"]))
    elif c["verdict"] != "past":
        lines.append(f"    {round(c['probabilityFits'] * 100)}% likely to finish the open part "
                     f"in {c['days']}d — {c['verdict']}"
                     + (f"; size {c['sizeVerdict']}" if c.get("sizeVerdict") else ""))
    return lines


def capacity_rows(ctx: dict, chosen: list[dict], *, seed, trials: int) -> list[dict]:
    """The load check of each iteration in `chosen`, against the history of its own team (the
    scope's team for a shared one) — what `capacity` and `context` both report."""
    cfg, day, policy = ctx["cfg"], ctx["day"], ctx["policy"]
    results = []
    for it in chosen:
        team = it.get("team") or ctx["scope"].get("team")
        rows = [r for r in ctx["rows"] if team is None or r["team"] == team]
        hist = fc.history(rows, day, policy)
        past = fc.iteration_history(rows, cfg["iterations"], it.get("team"), day)
        result = fc.capacity(it, team, _planned(it, ctx), hist, past, day, seed=seed,
                             trials=trials)
        results.append({**result, "teamHistory": fc.public_history(hist)})
    return results


def cmd_capacity(args, root: str, out: Emitter) -> int:
    """The load check of an iteration (the one named, else every iteration current today,
    narrowed by `--team`): what is planned in count and relative size, what the team delivered
    per past iteration, and the probability the open part fits the days left."""
    trials = getattr(args, "trials", None)
    if trials is not None and not 1 <= trials <= fc.MAX_TRIALS:
        return _refuse(args, out, "sp-forecast-bad-trials",
                       f"--trials takes 1..{fc.MAX_TRIALS}", given=trials)
    ctx, code = _read(args, root, out)
    if ctx is None:
        return code
    cfg, day, policy = ctx["cfg"], ctx["day"], ctx["policy"]
    team_arg = ctx["scope"].get("team")
    wanted = getattr(args, "iteration", None)
    if wanted:
        chosen = [i for i in cfg["iterations"] if i["id"] == wanted and i.get("start")
                  and i.get("end")]
        if not chosen:
            return _refuse(args, out, "sp-unknown-iteration",
                           f"`{wanted}` is no dated iteration of `specs.iterations`",
                           given=wanted)
    else:
        chosen = iterations.current_iterations(cfg["iterations"], day, team=team_arg,
                                               any_team=team_arg is None)
    results = capacity_rows(ctx, chosen, seed=getattr(args, "seed", None),
                            trials=trials or policy["trials"])
    obj = {"ok": True, "day": day, "policy": policy, "feed": ctx["store"]["feed"],
           **({"scope": ctx["scope"]} if ctx["scope"] else {}), "count": len(results),
           "iterations": results}
    if args.json:
        return _print_json(args, obj, "capacity")
    if not results:
        print(f"no iteration current on {day} (UTC)" + (f" for team {team_arg}" if team_arg
                                                         else "")
              + " — name one: cq specs capacity <iteration>")
        return 0
    lines = [f"capacity — {day} (UTC), in items and relative size, never hours"]
    for c in results:
        lines += _capacity_text(c)
    print("\n".join(lines))
    return 0

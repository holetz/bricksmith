"""`flow` and `forecast` — the flow metrics and the probabilistic forecast over the store's own
history (spec 754), read only. `capacity` left with the iterations (spec 2613).

Each verb reads the store once (`forecast.read_store`: both phases and the activity feed), narrows
the history and the items by the effective `--team`/`--area` (`spec_scope`, spec 752), and
derives everything at read time against the UTC day. No hours: items and days. Below
`specs.flow.minSamples` every block says `insufficient-history` and carries no number.
`--contract management/v1` wraps the payload as `flow` or `forecast`."""
from __future__ import annotations

import json

from quenching.specs import forecast as fc
from quenching.specs import iterations
from quenching.specs.backends import open_backend
from quenching.specs.commands.output import Emitter
from quenching.specs.config import load_config
from quenching.specs.contract import CONTRACTS, envelope
from quenching.specs.milestone_scope import ScopeIndex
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
    rows, counts = fc.departures(archived, store["events"], cfg, policy["cycleStart"])
    infos = {str(i["id"]): i for i in store["open"] + store["archived"]}
    return {"cfg": cfg, "scope": scope, "store": store, "policy": policy, "day": day,
            "reach": ScopeIndex(infos, cfg) if cfg.get("milestones") else None,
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
    aged = fc.aging(ctx["open"], ctx["store"]["events"], sle, policy, ctx["day"])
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
        service = spec_service(info, ctx["cfg"], ctx["day"], ctx["reach"])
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
    howmany = [k for k in ("by",) if getattr(args, k, None)]
    dues = bool(getattr(args, "dues", False))
    if len(when) + len(howmany) + int(dues) != 1:
        return None, _refuse(args, out, "sp-forecast-target",
                             "name one question: --items N, --epic E or --milestone M (when), "
                             "--by D (how many), or --dues")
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
            return None, _refuse(args, out, "sp-unknown-milestone",
                                 f"`{args.milestone}` is no milestone of `specs.milestones`",
                                 given=args.milestone)
        reach = ctx["reach"]
        left = {k for k in reach.stories(ms["id"]) if not reach.done(k)}
        specs = [i["id"] for i in ctx["open"] if str(i["id"]) in left]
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
    """The Monte Carlo over the history's daily throughput: when N items, an epic or a
    milestone are done (50/85/95), how many are done by a day, or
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

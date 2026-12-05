"""`context` — the chat context (spec 757): one compact snapshot of the project an AI chat
talks about, read only, kind `chatContext` under `--contract management/v1`.

One store read (`commands.forecast._read`) feeds every block through the derivations the
dedicated verbs use — `rank` order (`service`), dues at risk (`forecast.due_risk`), the aging
WIP (`forecast.aging`), capacity (`commands.forecast.capacity_rows`) — beside the actor and its
roles (`roles.role_report`), the feed (`activity.activity_payload`) and the directory. Scoped by
the effective `--team`/`--area` and by `--person` (owner or assignee), bounded by `--budget`
tokens (`specs.context.fit`). No email and no section body: ids, titles, names and derived
fields only."""
from __future__ import annotations

from quenching.specs import context as cx
from quenching.specs.commands.output import Emitter


def _refuse(args, out: Emitter, code: str, message: str, **extra) -> int:
    out.emit(args.json, {"ok": False, "code": code, "message": message, **extra},
             f"error: {message}")
    return 2


def _person(args, cfg: dict, actor: dict) -> tuple[str | None, str | None]:
    """`(person id, refusal message)` of `--person`: an id, a handle or `@me`."""
    value = getattr(args, "person", None)
    if not isinstance(value, str) or not value.strip():
        return None, None
    from quenching.specs.areas import resolve_person
    pid = resolve_person(value, cfg["people"], actor)
    if pid is None:
        return None, ("`--person @me` needs a current actor: no person of the directory "
                      "matches this identity — set QUENCHING_ACTOR")
    if pid not in {p["id"] for p in cfg["people"]}:
        return None, f"`{value}` is no person of `specs.people` (id or handle)"
    return pid, None


def _actor_block(report: dict, cfg: dict) -> dict:
    a = report["actor"]
    name = next((p["name"] for p in cfg["people"] if p["id"] == a["id"]), None)
    return {"id": a["id"], "name": name, "roles": a["roles"], "via": a["via"],
            "ambiguous": a["ambiguous"], "agent": a["agent"], "mode": report["mode"],
            "may": [r["action"] for r in report["actions"] if r["allowed"]],
            "mayNot": [r["action"] for r in report["actions"] if not r["allowed"]]}


def _ranked(infos: list[dict], cfg: dict, day: str) -> list[tuple]:
    """`(info, service)` in `rank` order."""
    from quenching.specs.service import rank_key, spec_service
    policy = cfg["classesOfService"]
    rows = []
    for info in infos:
        service = spec_service(info, cfg, day)
        rows.append((rank_key(service, policy, (info.get("frontmatter") or {}).get("priority"),
                              info.get("date"), info["id"]), info, service))
    rows.sort(key=lambda r: r[0])
    return [(info, service) for _, info, service in rows]


def _demand(ranked: list[tuple], cfg: dict) -> dict:
    from quenching.specs.areas import spec_scope
    from quenching.specs.iterations import spec_plan
    from quenching.specs.service import rank_reason, tier_of
    policy = cfg["classesOfService"]
    rows = [{"rank": n, "tier": tier_of(service, policy), "id": info["id"],
             "title": (info.get("frontmatter") or {}).get("title", ""),
             "stage": info.get("stage"), "classOfService": service["classOfService"],
             "due": service["due"], "wsjf": service["wsjf"],
             "team": spec_scope(info, cfg)["team"], "iteration": spec_plan(info, cfg)["iteration"],
             "reason": rank_reason(service, policy)}
            for n, (info, service) in enumerate(ranked, 1)]
    return cx.listed(rows, cx.CAPS["demand"])


def _activity(root: str, scope: dict, person: str | None, day: str) -> dict:
    """The feed over `DEFAULT_SINCE` back from the snapshot's `day` at the current UTC time, so
    the window follows the same day every other block is derived against."""
    from datetime import datetime, date
    from quenching.specs.activity import DEFAULT_SINCE, activity_payload, now_utc
    now = datetime.combine(date.fromisoformat(day), now_utc().timetz())
    obj, err = activity_payload(root, since=DEFAULT_SINCE, team=scope.get("team"),
                                area=scope.get("area"), actor=person, now=now)
    if err:
        return {"status": err.get("code"), "since": None, "count": 0, "byKind": {},
                "byActor": {}, "recent": []}
    return {"status": "ok", "since": obj["since"], **cx.activity_summary(obj["events"])}


def _capacity(rows: list[dict]) -> dict:
    items = [{"iteration": c["iteration"], "team": c["team"], "verdict": c["verdict"],
              "probabilityFits": c.get("probabilityFits"),
              **({"sizeVerdict": c["sizeVerdict"]} if c.get("sizeVerdict") else {}),
              "open": c["load"]["open"], "done": c["load"]["done"]} for c in rows]
    return cx.listed(items)


def cmd_context(args, root: str, out: Emitter) -> int:
    budget = cx.clamp_budget(getattr(args, "budget", None))
    if budget is None:
        return _refuse(args, out, "sp-context-bad-budget",
                       f"--budget takes {cx.MIN_BUDGET}..{cx.MAX_BUDGET} tokens",
                       given=getattr(args, "budget", None))
    from quenching.specs import forecast as fc
    from quenching.specs import iterations
    from quenching.specs.commands import forecast as fcmd
    trials = getattr(args, "trials", None)
    if trials is not None and not 1 <= trials <= fc.MAX_TRIALS:
        return _refuse(args, out, "sp-forecast-bad-trials",
                       f"--trials takes 1..{fc.MAX_TRIALS}", given=trials)
    ctx, code = fcmd._read(args, root, out)
    if ctx is None:
        return code
    from quenching.specs.areas import spec_scope
    from quenching.specs.roles import role_report
    cfg, day, policy, scope = ctx["cfg"], ctx["day"], ctx["policy"], ctx["scope"]
    report = role_report(root, cfg=cfg)
    person, refusal = _person(args, cfg, report["actor"])
    if refusal:
        return _refuse(args, out, "sp-unknown-person", refusal, given=args.person)
    infos = ctx["open"]
    if person:
        infos = [i for i in infos if person == (s := spec_scope(i, cfg))["owner"]
                 or person in s["assignees"]]
    seed, trials = getattr(args, "seed", None), trials or policy["trials"]
    ranked = _ranked(infos, cfg, day)
    queue = [{"id": i["id"], "title": (i.get("frontmatter") or {}).get("title", ""),
              "classOfService": sv["classOfService"], "due": sv["due"], "dueVia": sv["dueVia"]}
             for i, sv in ranked]   # the `forecast --dues` queue, in the same `rank` order
    dues = fc.due_risk(ctx["hist"], queue, day, seed=seed, trials=trials)
    sle = fc.sle(ctx["hist"], policy)
    aged = fc.aging(infos, ctx["store"]["events"], sle, policy, day)
    teams = [t for t in cfg["teams"] if (not scope.get("team") or t["id"] == scope["team"])
             and (not person or person in t["members"])]
    team_ids = {t["id"] for t in teams}
    chosen = iterations.current_iterations(cfg["iterations"], day, team=scope.get("team"),
                                           any_team=scope.get("team") is None)
    if person and not scope.get("team"):
        chosen = [i for i in chosen if i.get("team") is None or i.get("team") in team_ids]
    obj = {"ok": True, "day": day, **({"scope": {**scope, **({"person": person} if person
                                                              else {})}}
                                      if scope or person else {}),
           "actor": _actor_block(report, cfg),
           "teams": cx.listed([{"id": t["id"], "name": t["name"], "members": t["members"],
                                "areas": t.get("areas") or []} for t in teams]),
           "iterations": cx.listed([{"id": i["id"], "name": i.get("name"),
                                     "team": i.get("team"), "start": i["start"],
                                     "end": i["end"],
                                     "daysLeft": fc.days_between(day, i["end"])}
                                    for i in chosen]),
           "demand": _demand(ranked, cfg),
           "risks": {"dues": cx.dues_at_risk(dues),
                     "expedite": cx.expedite_wip([(i["id"], s) for i, s in ranked],
                                                 cfg["classesOfService"]["expedite"]
                                                 ["wipLimit"]),
                     "aging": cx.aging_alerts(aged, sle["status"])},
           "activity": _activity(root, scope, person, day),
           "capacity": _capacity(fcmd.capacity_rows(ctx, chosen, seed=seed, trials=trials)),
           "tools": cx.CHAT_TOOLS}
    obj = cx.fit(obj, budget)
    if args.json:
        return fcmd._print_json(args, obj, "chatContext")
    print(_text(obj))
    return 0


def _text(obj: dict) -> str:
    a, risks = obj["actor"], obj["risks"]
    who = f"{a['id']} ({', '.join(a['roles']) or 'no roles'})" if a["id"] else "no actor"
    lines = [f"context — {obj['day']} (UTC)" + (f", scope {obj['scope']}" if obj.get("scope")
                                                else ""),
             f"  actor: {who} · may {', '.join(a['may']) or '—'}",
             f"  teams: {', '.join(t['id'] for t in obj['teams']['items']) or '—'}",
             f"  iterations: {', '.join(i['id'] for i in obj['iterations']['items']) or '—'}",
             f"  demand: {obj['demand']['count']} open"]
    lines += [f"    {r['rank']:>3}. {str(r['id']):<8} {r['title'][:52]}"
              for r in obj["demand"]["items"]]
    lines.append(f"  risks: {risks['dues']['count']} due(s) at risk · expedite "
                 f"{risks['expedite']['count']}/{risks['expedite']['limit']} · "
                 f"{risks['aging']['count']} aging")
    lines.append(f"  activity since {obj['activity']['since'] or '—'}: "
                 f"{obj['activity']['count']} event(s)")
    lines += [f"  capacity {c['iteration']}: {c['verdict']}" for c in obj["capacity"]["items"]]
    b = obj["budget"]
    lines.append(f"  budget: {b['used']}/{b['tokens']} tokens"
                 + (f", cut {', '.join(c['section'] for c in b['truncated'])}"
                    if b["truncated"] else ""))
    return "\n".join(lines)


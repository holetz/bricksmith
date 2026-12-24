"""`context` — the chat context (spec 757): one compact snapshot of the project an AI chat
talks about, read only, kind `chatContext` under `--contract management/v1`.

One store read (`commands.forecast._read`) feeds every block through the derivations the
dedicated verbs use — `rank` order (`service`), dues at risk (`forecast.due_risk`), the aging
WIP (`forecast.aging`) — beside the actor and its
roles (`roles.role_report`), the feed (`activity.activity_payload`) and the directory. Scoped by
the effective `--team`/`--area` and by `--person` (owner or assignee), bounded by `--budget`
tokens (`specs.context.fit`). No email and no section body: ids, titles, names and derived
fields only."""
from __future__ import annotations

from quenching.specs import context as cx
from quenching.specs.commands.output import Emitter
from quenching.specs.selective import load_release_calendar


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


def _ranked(infos: list[dict], cfg: dict, day: str, reach=None, history=None) -> list[tuple]:
    """`(info, service)` in `rank` order."""
    from quenching.specs.service import order_front
    return [(info, service) for _, info, service in order_front(infos, cfg, day, reach, history)]


def _demand(ranked: list[tuple], cfg: dict) -> dict:
    from quenching.specs.areas import spec_scope
    from quenching.specs.service import rank_reason, tier_of
    policy = cfg["classesOfService"]
    rows = [{"rank": n, "tier": tier_of(service, policy), "id": info["id"],
             "title": (info.get("frontmatter") or {}).get("title", ""),
             "stage": info.get("stage"), "classOfService": service["classOfService"],
             "due": service["due"], "wsjf": service["wsjf"],
             "team": spec_scope(info, cfg)["team"],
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


def _news(root: str, ctx: dict, infos: list[dict]) -> dict:
    """What is new, as counts: the unplaced specs of the scope and the store's notes, unread for
    the current person and open. `None` is unknown (no reader, a store with no notes, a project
    nobody could read), never zero."""
    from quenching.specs import notes as model
    from quenching.specs.backends.base import SpecBackend
    from quenching.specs.commands.notes import _reader
    from quenching.specs.commands.read import unplaced
    from quenching.specs.milestone_scope import ScopeIndex
    cfg, backend = ctx["cfg"], ctx["backend"]
    held = {str(i["id"]): i for i in ctx["store"]["open"] + ctx["store"]["archived"]}
    free, _ = unplaced(backend, cfg, ctx["reach"] or ScopeIndex(held, cfg))
    out = {"unplaced": None if free is None else sum(str(i["id"]) in free for i in infos),
           "unread": None, "open": None}
    if type(backend).read_log is SpecBackend.read_log:
        return out
    notes = model.parse_notes(backend.read_log("notes"))
    reader, _ = _reader(root, cfg)
    if reader:
        marks = model.read_marks(backend.read_log("reads"), reader)
        out["unread"] = sum(model.is_unread(n, marks, reader) for n in notes)
    out["open"] = len(model.open_ids(notes))
    return out


def cmd_context(args, root: str, out: Emitter) -> int:
    budget = cx.clamp_budget(getattr(args, "budget", None))
    if budget is None:
        return _refuse(args, out, "sp-context-bad-budget",
                       f"--budget takes {cx.MIN_BUDGET}..{cx.MAX_BUDGET} tokens",
                       given=getattr(args, "budget", None))
    from quenching.specs import forecast as fc
    from quenching.specs.commands import forecast as fcmd
    trials = getattr(args, "trials", None)
    if trials is not None and not 1 <= trials <= fc.MAX_TRIALS:
        return _refuse(args, out, "sp-forecast-bad-trials",
                       f"--trials takes 1..{fc.MAX_TRIALS}", given=trials)
    calendar, err = load_release_calendar(root)
    if calendar is None:
        return out.emit_err(args.json, err)
    ctx, code = fcmd._read(args, root, out)
    if ctx is None:
        return code
    from quenching.git.window import risk as window_risk
    from quenching.specs.areas import spec_scope
    from quenching.specs.roles import role_report
    cfg, day, policy, scope = ctx["cfg"], ctx["day"], ctx["policy"], ctx["scope"]
    report = role_report(root, cfg=cfg)
    person, refusal = _person(args, cfg, report["actor"])
    if refusal:
        return _refuse(args, out, "sp-unknown-person", refusal, given=args.person)
    infos, archived = ctx["open"], ctx["archived"]
    if person:
        infos, archived = ([i for i in group if person == (s := spec_scope(i, cfg))["owner"]
                            or person in s["assignees"]] for group in (infos, archived))
    seed, trials = getattr(args, "seed", None), trials or policy["trials"]
    from quenching.specs.commands.effort import store_history
    ranked = _ranked(infos, cfg, day, ctx["reach"], store_history(ctx["store"]))
    queue = [{"id": i["id"], "title": (i.get("frontmatter") or {}).get("title", ""),
              "classOfService": sv["classOfService"], "due": sv["due"], "dueVia": sv["dueVia"]}
             for i, sv in ranked]   # the `forecast --dues` queue, in the same `rank` order
    dues = fc.due_risk(ctx["hist"], queue, day, seed=seed, trials=trials)
    sle = fc.sle(ctx["hist"], policy)
    aged = fc.aging(infos, ctx["store"]["events"], sle, policy, day, ctx["cfg"])
    window = window_risk(root)
    teams = [t for t in cfg["teams"] if (not scope.get("team") or t["id"] == scope["team"])
             and (not person or person in t["members"])]
    obj = {"ok": True, "day": day, **({"scope": {**scope, **({"person": person} if person
                                                              else {})}}
                                      if scope or person else {}),
           "actor": _actor_block(report, cfg),
           "teams": cx.listed([{"id": t["id"], "name": t["name"], "members": t["members"],
                                "areas": t.get("areas") or []} for t in teams]),
           "demand": _demand(ranked, cfg),
           "risks": {"dues": cx.dues_at_risk(dues),
                     "expedite": cx.expedite_wip([(i["id"], s) for i, s in ranked],
                                                 cfg["classesOfService"]["expedite"]
                                                 ["wipLimit"]),
                     "aging": cx.aging_alerts(aged, sle["status"]),
                     **({"window": window} if window else {}),
                     **cx.integration_risks(fc.integration_alert(
                         calendar, archived, ctx["store"], policy, day))},
           "news": _news(root, ctx, infos),
           "activity": _activity(root, scope, person, day),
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
             f"  demand: {obj['demand']['count']} open"]
    lines += [f"    {r['rank']:>3}. {str(r['id']):<8} {r['title'][:52]}"
              for r in obj["demand"]["items"]]
    lines.append(f"  risks: {risks['dues']['count']} due(s) at risk · expedite "
                 f"{risks['expedite']['count']}/{risks['expedite']['limit']} · "
                 f"{risks['aging']['count']} aging"
                 + (f" · {risks['overAge']['count']} over age on integration"
                    if "overAge" in risks else "")
                 + (f" · release due (next {risks['nextRelease']})"
                    if risks.get("releaseDue") else ""))
    lines.append("  new: " + " · ".join(f"{'?' if v is None else v} {k}"
                                        for k, v in obj["news"].items()))
    window = risks.get("window")
    if window:
        lines.append(f"  release window: {window['release']} open for {window['ageDays']} day(s), "
                     f"by {window['openedBy']}, members {', '.join(window['members'])}"
                     if window["status"] == "open" else
                     f"  release window: unreadable — {window['message']}")
    lines.append(f"  activity since {obj['activity']['since'] or '—'}: "
                 f"{obj['activity']['count']} event(s)")
    b = obj["budget"]
    lines.append(f"  budget: {b['used']}/{b['tokens']} tokens"
                 + (f", cut {', '.join(c['section'] for c in b['truncated'])}"
                    if b["truncated"] else ""))
    return "\n".join(lines)


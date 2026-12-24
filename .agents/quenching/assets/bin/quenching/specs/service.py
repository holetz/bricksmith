"""A spec's class of service, its effective due date, its relative cost of delay and the WSJF
drafted from them — and the one order `cq specs rank` applies to the open front.

A spec carries two frontmatter keys and a record: `classOfService` (`expedite`, `fixed-date`,
`standard`, `intangible`), `due` (the committed `YYYY-MM-DD` day) and `costOfDelay: {business,
time, risk, size?, date}` — relative values on a modified Fibonacci scale and an optional
relative t-shirt `size`. No hours or minutes here: the size only divides the WSJF, and the minutes a
spec asks for are `effort`'s.

The policy per class lives in `specs.classesOfService` (`{expedite: {wipLimit}, fixed-date:
{leadDays}, intangible: {promoteAfterDays}}`); `read_policy` completes it with the defaults and
never refuses. Everything else is derived at read time against a given day (UTC by default)."""
from __future__ import annotations

import datetime as _dt

from quenching.specs import iterations as _iterations
from quenching.specs.iterations import (_day, _text, declared_milestones, spec_plan,
                                        unread_milestone)

CLASSES = ("expedite", "fixed-date", "standard", "intangible")
DEFAULT_CLASS = "standard"
COD_FIELDS = ("business", "time", "risk")
COD_SCALE = ("1", "2", "3", "5", "8", "13", "20")
SIZES = {"xs": 1, "s": 2, "m": 3, "l": 5, "xl": 8}
# The human attention a spec asks for, in minutes, on the same scale: up to each ceiling, else the last.
ATTENTION_SIZE = ((5, 1), (15, 2), (30, 3), (60, 5))
ATTENTION_MAX_SIZE = 8
COMPLEXITY_SIZE = {"low": 2, "medium": 3, "high": 5, "xhigh": 8}
# The size a spec with no `priority.complexity` reads at: `spec-driven.md` §The scale reads an
# absent depth as `high`.
DEFAULT_COMPLEXITY = "high"
POLICY = {"expedite": {"wipLimit": 1}, "fixed-date": {"leadDays": 14},
          "intangible": {"promoteAfterDays": 90}}
TIERS = ("expedite", "fixed-date due", "by milestone", "by WSJF", "intangible")


def _issue(message: str, **extra) -> dict:
    return {"code": "sp-service-malformed", "message": message, "key": "classesOfService",
            **extra}


def read_policy(values: dict) -> tuple[dict, list[dict]]:
    """`(policy, issues)`: `specs.classesOfService` completed with the defaults. A value that is
    no non-negative integer, a class outside `CLASSES` or an unknown knob is dropped and
    reported; the default stands in its place."""
    policy = {cls: dict(knobs) for cls, knobs in POLICY.items()}
    raw = values.get("classesOfService")
    if raw is None:
        return policy, []
    if not isinstance(raw, dict):
        return policy, [_issue("`classesOfService` must be an object keyed by class")]
    issues: list[dict] = []
    for cls, knobs in raw.items():
        if cls not in POLICY:
            issues.append(_issue(f"`classesOfService.{cls}` is no class with a policy "
                                 f"({', '.join(POLICY)})", cls=cls))
            continue
        if not isinstance(knobs, dict):
            issues.append(_issue(f"`classesOfService.{cls}` must be an object", cls=cls))
            continue
        for name, value in knobs.items():
            if name not in POLICY[cls]:
                issues.append(_issue(f"`classesOfService.{cls}.{name}` is read by nothing "
                                     f"(known: {', '.join(POLICY[cls])})", cls=cls, knob=name))
            elif isinstance(value, bool) or not isinstance(value, int) or value < 0:
                issues.append(_issue(f"`classesOfService.{cls}.{name}` must be a non-negative "
                                     f"integer; the default {POLICY[cls][name]} applies",
                                     cls=cls, knob=name))
            else:
                policy[cls][name] = value
    return policy, issues


def class_of(fm: dict, cfg: dict | None = None) -> tuple[str, str]:
    """`(class, classVia)`: the declared class when it is one of `CLASSES` (`declared`), else the
    `classOfService` of the spec's `workItemType` entry in `cfg` (`type`), else `standard`."""
    declared = _text(fm.get("classOfService"))
    if declared in CLASSES:
        return declared, "declared"
    kind = _text(fm.get("workItemType"))
    entry = ((cfg or {}).get("workItemTypes") or {}).get(kind) or {}
    if entry.get("classOfService") in CLASSES:
        return entry["classOfService"], "type"
    return DEFAULT_CLASS, "default"


def effective_due(info: dict, cfg: dict, day: str | None = None, scope=None) -> dict:
    """`{due, dueVia, dueMilestone, dueReason}`: the declared `due` when it is a real day
    (`declared`), else the earliest due among the milestones not delivered that the spec serves
    (`milestone`), else nothing. With `scope` (a `ScopeIndex`) those include the ones reached
    through a feature, an epic or a dependency, which `dueReason` names."""
    fm = info.get("frontmatter") or {}
    declared = _day(fm.get("due"))
    if declared:
        return {"due": declared, "dueVia": "declared", "dueMilestone": None, "dueReason": None}
    plan = spec_plan(info, cfg, day, scope)
    if plan["milestoneDue"]:
        why = scope.for_spec(info.get("id")).get(plan["milestone"]) if scope else None
        return {"due": plan["milestoneDue"], "dueVia": "milestone",
                "dueMilestone": plan["milestone"], "dueReason": why["via"] if why else "direct"}
    unread = any(unread_milestone(m, cfg) for m in plan["milestones"])
    return {"due": None, "dueVia": None, "dueMilestone": None,
            "dueReason": "milestone-unread" if unread else None}


def days_between(start: str, end: str) -> int:
    return (_dt.date.fromisoformat(end) - _dt.date.fromisoformat(start)).days


def due_state(due: str | None, day: str, lead_days: int) -> tuple[str | None, int | None]:
    """`(dueState, daysToDue)`: `late` before `day`, `near` within `lead_days` (inclusive),
    `open` beyond; `(None, None)` with no due."""
    if not due:
        return None, None
    left = days_between(day, due)
    if left < 0:
        return "late", left
    return ("near" if left <= lead_days else "open"), left


def _scale(value) -> int | None:
    text = str(value).strip() if value is not None else ""
    return int(text) if text in COD_SCALE else None


def cost_of_delay(rec) -> dict:
    """`{business, time, risk, costOfDelay, missing}`: the three relative components and their
    sum; a component absent or off the scale is `missing`, and the sum is then null."""
    rec = rec if isinstance(rec, dict) else {}
    parts = {k: _scale(rec.get(k)) for k in COD_FIELDS}
    missing = [k for k, v in parts.items() if v is None]
    return {**parts, "costOfDelay": None if missing else sum(parts.values()),
            "missing": missing}


def attention_of(fm: dict) -> dict | None:
    """`{minutes, origin, by}` of the recorded human attention; None without a whole record. The
    history never estimates it."""
    if not fm.get("humanEffort"):
        return None
    from quenching.specs.effort import human_view     # deferred: most specs carry no effort
    view = human_view(fm["humanEffort"])
    if view["total"] is None:
        return None
    return {"minutes": view["total"], "origin": view["origin"], "by": view["by"]}


def job_size(fm: dict, attention: bool = True) -> dict:
    """`{size, jobSize, jobSizeVia}`: the relative `costOfDelay.size`, else the recorded human
    attention, else the spec's `priority.complexity`, else the default depth. `attention=False`
    keeps the size the departures of the history were labelled with."""
    rec = fm.get("costOfDelay") if isinstance(fm.get("costOfDelay"), dict) else {}
    size = str(rec.get("size") or "").strip().lower()
    if size in SIZES:
        return {"size": size, "jobSize": SIZES[size], "jobSizeVia": "size"}
    held = attention_of(fm) if attention else None
    if held:
        units = next((n for top, n in ATTENTION_SIZE if held["minutes"] <= top), ATTENTION_MAX_SIZE)
        return {"size": None, "jobSize": units, "jobSizeVia": "attention"}
    prio = fm.get("priority") if isinstance(fm.get("priority"), dict) else {}
    complexity = str(prio.get("complexity") or "").strip().lower()
    if complexity in COMPLEXITY_SIZE:
        return {"size": None, "jobSize": COMPLEXITY_SIZE[complexity],
                "jobSizeVia": "complexity"}
    return {"size": None, "jobSize": COMPLEXITY_SIZE[DEFAULT_COMPLEXITY],
            "jobSizeVia": "default"}


def _milestone_key(order, due, ident) -> tuple:
    """The place of one milestone among the others: the ordered ones first, then by date and id."""
    return (0 if order else 1, order or 0, due or "9999-12-31", ident)


def direction_of(info: dict, cfg: dict, scope=None) -> dict | None:
    """The first milestone not delivered in the queue among those the spec cites or, with `scope`
    (a `ScopeIndex`), reaches: `{milestone, position, order, due, motive, via, because}`."""
    reach = scope.for_spec(info.get("id")) if scope else {}
    served = set(declared_milestones(info.get("frontmatter") or {})) | set(reach)
    queue = sorted((m for m in cfg.get("milestones") or [] if not m.get("delivered")),
                   key=lambda m: _milestone_key(m.get("order"), m.get("due"), m["id"]))
    for position, m in enumerate(queue, 1):
        if m["id"] in served:
            why = reach.get(m["id"]) or {"via": "direct", "because": ""}
            return {"milestone": m["id"], "position": position, "order": m.get("order"),
                    "due": m.get("due"), "motive": m.get("motive"), "via": why["via"],
                    "because": why["because"]}
    return None


def _effort_behind(info: dict, history=None) -> dict:
    """`{attention, agentMinutes, agentOrigin}` of a spec with recorded human attention, else
    `{}`: the agent's time only breaks ties among those, so a queue with none keeps its order.
    `history(info)` is the estimate that stands where no agent value is fixed."""
    fm = info.get("frontmatter") or {}
    attention = attention_of(fm)
    if not attention:
        return {}
    from quenching.specs.effort import agent_view
    view = agent_view(fm.get("agentEffort"))
    if view["minutes"] is None and history:
        view = agent_view(None, history(info))
    method = view.get("method")
    return {"attention": attention, "agentMinutes": view["minutes"],
            "agentOrigin": f"{view['origin']}, method {method}" if method else view["origin"]}


def spec_service(info: dict, cfg: dict, day: str | None = None, scope=None,
                 history=None) -> dict:
    """Everything `rank` and `status` explain about a spec's service, components included:
    `{classOfService, classVia, due, dueVia, dueMilestone, dueReason, dueState, daysToDue,
    business, time, risk, costOfDelay, size, jobSize, jobSizeVia, wsjf, missing, ageDays,
    direction}`, plus `_effort_behind` where human attention is recorded."""
    day = day or _iterations.today()
    fm = info.get("frontmatter") or {}
    policy = cfg.get("classesOfService") or POLICY
    cls, via = class_of(fm, cfg)
    due = effective_due(info, cfg, day, scope)
    state, left = due_state(due["due"], day, policy["fixed-date"]["leadDays"])
    cod = cost_of_delay(fm.get("costOfDelay"))
    size = job_size(fm)
    wsjf = round(cod["costOfDelay"] / size["jobSize"], 2) if cod["costOfDelay"] else None
    captured = _day(info.get("date") or fm.get("date"))
    return {"classOfService": cls, "classVia": via, **due, "dueState": state,
            "daysToDue": left, "business": cod["business"], "time": cod["time"],
            "risk": cod["risk"], "costOfDelay": cod["costOfDelay"], **size, "wsjf": wsjf,
            "missing": cod["missing"], "direction": direction_of(info, cfg, scope),
            **_effort_behind(info, history),
            "ageDays": max(0, days_between(captured, day)) if captured else None}


def tier_of(service: dict, policy: dict) -> int:
    """0 expedite · 1 fixed-date near or late · 2 in the scope of a milestone not delivered ·
    3 by WSJF, with no milestone · 4 intangible not yet aged past `promoteAfterDays`. Tiers 2
    and 3 hold the standard ones, a fixed-date still far or undated and an aged intangible."""
    cls = service["classOfService"]
    if cls == "expedite":
        return 0
    if cls == "fixed-date" and service["dueState"] in ("near", "late"):
        return 1
    if cls == "intangible" and (service["ageDays"] or 0) < policy["intangible"]["promoteAfterDays"]:
        return 4
    return 2 if service.get("direction") else 3


def _level(priority) -> float:
    if isinstance(priority, dict):
        try:
            return float(str(priority.get("level", "")).strip())
        except ValueError:
            pass
    return float("inf")


def rank_key(service: dict, policy: dict, priority, date: str, ident) -> tuple:
    """The class-of-service order: the tier, then the earliest due inside the two dated tiers or
    the milestone's place inside the milestone one, the highest WSJF (null last), then, among
    specs of one WSJF with recorded human attention, the least agent time (ahead of those with
    none), the triage's `priority.level`, the capture date and the id."""
    tier = tier_of(service, policy)
    due = (service["due"] or "9999-12-31") if tier in (0, 1) else ""
    wsjf = service["wsjf"]
    held = service["direction"] if tier == 2 else None
    milestone = _milestone_key(held["order"], held["due"], held["milestone"]) if held else ()
    agent = service.get("agentMinutes") if wsjf is not None else None
    return (tier, due, milestone, 0 if wsjf is not None else 1, -(wsjf or 0),
            (1, 0) if agent is None else (0, agent), _level(priority), date or "", str(ident))


def rank_group(key: tuple) -> list:
    """What a `rank_key` orders before `priority.level`: a move by level only holds inside it."""
    agent = key[-4]
    return list(key[:-4]) + ([agent[1]] if agent[0] == 0 else [])


def order_front(infos, cfg: dict, day: str | None = None, scope=None,
                history=None) -> list[tuple]:
    """`(key, info, service)` of every document, in the one order `rank`, `forecast --dues`,
    `context`, a run set and the board read. Each `info` carries its `id`."""
    policy = cfg["classesOfService"]
    rows = []
    for info in infos:
        service = spec_service(info, cfg, day, scope, history)
        key = rank_key(service, policy, (info.get("frontmatter") or {}).get("priority"),
                       info.get("date"), info["id"])
        rows.append((key, info, service))
    rows.sort(key=lambda r: r[0])
    return rows


def rank_reason(service: dict, policy: dict) -> str:
    """The rule that put the spec in its place, with the numbers behind it."""
    tier = tier_of(service, policy)
    due = service["due"]
    when = ""
    if due:
        left = service["daysToDue"]
        when = (f"due {due} ({-left}d late)" if left < 0 else f"due {due} (in {left}d)") \
            + (f" via milestone {service['dueMilestone']}" if service["dueVia"] == "milestone"
               else "") \
            + (f" ({service['dueReason']})" if service.get("dueReason") not in (None, "direct")
               else "")
    elif service.get("dueReason") == "milestone-unread":
        when = "due unknown (a milestone could not be read)"
    if service["wsjf"] is not None:
        value = (f"WSJF {service['wsjf']} = {service['costOfDelay']}/{service['jobSize']} "
                 f"({service['jobSizeVia']})")
        held = service.get("attention")
        if held:
            agent = service["agentMinutes"]
            value += f"; attention {held['minutes']} min ({held['origin']}), agent " \
                + ("no basis" if agent is None else f"{agent} min ({service['agentOrigin']})")
    else:
        value = f"no cost of delay — {', '.join(service['missing'])} missing"
    if tier == 0:
        return "expedite" + (f", {when}" if when else "") + f"; {value}"
    if tier == 1:
        return f"fixed-date {when}, inside the {policy['fixed-date']['leadDays']}d lead"
    if tier == 4:
        return f"intangible; {value}"
    lead = service["classOfService"]
    if lead == "intangible":
        lead = f"intangible aged {service['ageDays']}d"
    elif lead == "fixed-date":
        lead = f"fixed-date {when}" if when else "fixed-date with no due"
    if when and not due and service["classOfService"] != "fixed-date":
        lead += f", {when}"
    if tier == 2:
        lead = f"{_direction_reason(service['direction'])}; {lead}"
    return f"{lead}; {value}"


def _direction_reason(held: dict) -> str:
    """Which milestone placed the spec, its position, the recorded motive and, for a spec the
    milestone reaches without citing it, through what."""
    motive = " ".join(str(held["motive"] or "").split())
    text = f"milestone {held['milestone']} (#{held['position']}" \
        + (f": {motive}" if motive else "") + ")"
    if held["via"] != "direct":
        text += f" through {held['via']} of {held['because']}"
    return text

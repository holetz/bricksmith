"""`service` and `due` — a spec's class of service and its committed due date — and `rank`, the
open front in class-of-service order with the WSJF drafted from the cost of delay.

The two setters write ONE frontmatter key each (`classOfService`, `due`) through the backend, in
the mold of `cmd_plan_field`: no value reads (the declared value and the derived service), a value
writes after checking it, `--clear` removes the key. The cost of delay is the `costOfDelay`
record, written by `cq specs record`. The git store's write path turns each write into an event."""
from __future__ import annotations

import json

from quenching.specs.areas import spec_scope
from quenching.specs.backends import open_backend
from quenching.specs.commands.effort import agent_history
from quenching.specs.commands.fields import parse_field_date
from quenching.specs.commands.output import Emitter, display_locator, read_one
from quenching.specs.commands.read import (_matches, epic_meta, mark_waits, plan_filters, plan_row,
                                          project_scope, scope_filters)
from quenching.specs.config import load_config
from quenching.specs.contract import CONTRACTS, envelope
from quenching.specs import iterations
from quenching.specs.parse import derive_info
from quenching.specs.parse.fields import (scalar_break, set_frontmatter_key,
                                          strip_frontmatter_keys)
from quenching.specs.milestone_scope import load_scope
from quenching.specs.service import (CLASSES, TIERS, order_front, rank_group, rank_reason,
                                     spec_service, tier_of)

# The verb → the frontmatter key it writes.
SERVICE_KEYS = {"service": "classOfService", "due": "due"}


def _refuse(args, out: Emitter, code: str, message: str, **extra) -> int:
    out.emit(args.json, {"ok": False, "code": code, "field": SERVICE_KEYS[args.field],
                         "message": message, **extra}, f"error: {message}")
    return 2


def _shown(key: str, current, service: dict) -> str:
    if key == "due":
        if current:
            return str(current)
        if service["due"]:
            return f"(none declared; effective {service['due']} via milestone " \
                   f"{service['dueMilestone']})"
        return "(none)"
    return current or f"(none; reads {service['classOfService']})"


def cmd_service_field(args, root: str, out: Emitter) -> int:
    """Read or set ONE of `classOfService` (verb `service`) and `due`. `args.field` names the
    verb."""
    key = SERVICE_KEYS[args.field]
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    info, err = read_one(backend, args.spec, out)
    if err:
        return out.emit_err(args.json, err)
    cfg = load_config(root)
    current = info["frontmatter"].get(key) or None
    clear = getattr(args, "clear", False)
    if args.value is not None and clear:
        return _refuse(args, out, "sp-scope-conflict", "give a value or --clear — one of them")

    if args.value is None and not clear:
        service = spec_service(info, cfg, scope=load_scope(backend, cfg),
                               history=agent_history(backend))
        out.emit(args.json, {"ok": True, "id": info["id"], key: current, "service": service},
                 f"{info['id']} — {key}: {_shown(key, current, service)}")
        return 0

    if clear:
        if current is not None:
            backend.write_spec(info, strip_frontmatter_keys(info["text"], (key,)))
        out.emit(args.json, {"ok": True, "id": info["id"], key: None, "previous": current},
                 f"{info['id']} — {key}: cleared" + (f"  (was {current})" if current else ""))
        return 0

    value = args.value.strip()
    bad = scalar_break(value)
    if bad or not value:
        return _refuse(args, out, "sp-bad-scalar", f"`{key}:` is one non-empty line — "
                                                   f"got {bad or 'nothing'}")
    if key == "due":
        stored = parse_field_date(value)
        if stored is None:
            return _refuse(args, out, "sp-bad-due", f"'{value}' is not a real YYYY-MM-DD date",
                           given=value)
    else:
        stored = value.lower()
        if stored not in CLASSES:
            return _refuse(args, out, "sp-unknown-class",
                           f"`{value}` is no class of service ({', '.join(CLASSES)})",
                           given=value, known=list(CLASSES))
    text = set_frontmatter_key(info["text"], key, stored)
    backend.write_spec(info, text)
    obj = {"ok": True, "id": info["id"], key: stored, "previous": current}
    after = spec_service({**info, "frontmatter": {**info["frontmatter"], key: stored}}, cfg,
                         scope=load_scope(backend, cfg))
    missing_due = stored == "fixed-date" and not after["due"]
    if missing_due:
        obj["dueMissing"] = True
    out.emit(args.json, obj,
             f"{info['id']} — {key}: {stored}"
             + (f"  (was {current})" if current and current != stored else "")
             + ("\n  warning: fixed-date with no due — set `cq specs due` or a milestone "
                "with a due" if missing_due else ""))
    return 0


def _rank_row(position: int, key: tuple, s: dict, info: dict, service: dict, policy: dict,
              cfg: dict, root: str, reach=None) -> dict:
    fm = info["frontmatter"]
    plan = plan_row(info, cfg, reach)
    return {"rank": position, "tier": tier_of(service, policy), "group": rank_group(key),
            "reason": rank_reason(service, policy),
            "id": s["id"], "title": fm.get("title", "") or s.get("title", ""),
            "phase": s["phase"], "stage": info["stage"],
            "path": display_locator(s["path"], root),
            "priority": fm.get("priority") or None,
            "team": spec_scope(info, cfg)["team"], **plan,
            "workItemType": epic_meta(s["id"], fm)["workItemType"],
            "classOfService": service["classOfService"], "due": service["due"],
            "dueVia": service["dueVia"], "service": service}


def cmd_rank(args, root: str, out: Emitter) -> int:
    """The open front in class-of-service order — expedite, fixed-date near or late, the rest by
    WSJF, intangible — each row with the rule that placed it and the components behind it.
    The 752 scope and 753 plan filters narrow it, `--service` to one class, and `--limit` keeps
    the top N rows (`count` stays the total, `returned` says how many came)."""
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    cfg = load_config(root)
    policy = cfg["classesOfService"]
    flt, pflt = scope_filters(args, root, cfg), plan_filters(args, cfg)
    wanted = (getattr(args, "service", None) or "").strip().lower() or None
    if wanted and wanted not in CLASSES:
        out.emit(args.json, {"ok": False, "code": "sp-unknown-class", "given": wanted,
                             "known": list(CLASSES),
                             "message": f"`{wanted}` is no class of service "
                                        f"({', '.join(CLASSES)})"},
                 f"error: `{wanted}` is no class of service")
        return 2
    limit = getattr(args, "limit", None)
    if limit is not None and limit < 1:
        out.emit(args.json, {"ok": False, "code": "sp-bad-limit", "given": limit,
                             "message": "`--limit` takes N >= 1"},
                 "error: `--limit` takes N >= 1")
        return 2
    day = iterations.today()
    specs = backend.list_specs("plans")
    batch = backend.read_specs([s["id"] for s in specs])
    reach, refusal = project_scope(backend, cfg, pflt)
    if refusal:
        return out.emit_err(args.json, refusal)
    listed, infos = {}, []
    for s in specs:
        info = batch.get(str(s["id"])) or derive_info(s, "")
        if (flt or pflt) and not _matches(info, cfg, flt, pflt, reach):
            continue
        listed[s["id"]] = s
        infos.append({**info, "id": s["id"]})
    ranked = [r for r in order_front(infos, cfg, day, reach, agent_history(backend))
              if not wanted or r[2]["classOfService"] == wanted]
    kept = ranked if limit is None else ranked[:limit]
    rows = [_rank_row(n, key, listed[info["id"]], info, service, policy, cfg, root, reach)
            for n, (key, info, service) in enumerate(kept, 1)]
    mark_waits(backend, rows, {str(info["id"]): info for _, info, _ in kept})
    obj = {"ok": True, "day": day, "policy": policy, "count": len(ranked),
           **({"returned": len(rows)} if limit is not None else {}),
           **({"scope": {**flt, **{k: v for k, v in pflt.items()
                                   if k not in ("current_ids", "within")}}}
              if flt or pflt else {}),
           **({"service": wanted} if wanted else {}), "specs": rows}
    if args.json:
        name = getattr(args, "contract", None)
        print(json.dumps(envelope(obj, "rankList", name) if name in CONTRACTS else obj,
                         indent=2, ensure_ascii=False))
        return 0
    if not rows:
        print("no open spec to rank" + (" in this scope" if flt or pflt or wanted else ""))
        return 0
    print(f"specs ranked by class of service — {len(ranked)} open, {day} (UTC)"
          + (f", top {len(rows)}" if len(rows) < len(ranked) else ""))
    for r in rows:
        kind = f" · {r['workItemType']}" if r["workItemType"] else ""
        print(f"  {r['rank']:>3}. {str(r['id']):<8} [{TIERS[r['tier']]}] {r['title'][:48]}{kind}\n"
              f"       {r['reason']}")
    return 0

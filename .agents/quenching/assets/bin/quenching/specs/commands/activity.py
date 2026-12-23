"""`activity` — the management activity feed the git store records, read only.

Every filter narrows the same `activity_payload` the MCP tool and the portal call;
`--contract management/v1` wraps it as `activity`, whose rows validate as `event`."""
from __future__ import annotations

import json

from quenching.specs.activity import activity_payload
from quenching.specs.commands.output import Emitter
from quenching.specs.contract import CONTRACTS, envelope


def _line(e: dict) -> str:
    who = e["actor"] or "—"
    fields = f"  {', '.join(e['fields'])}" if e["fields"] else ""
    scope = "".join(f"  {k}: {e[k]}" for k in ("team", "area") if e.get(k))
    return f"  {e['at']}  {e['spec']}  {e['kind']}{fields}  by {who}{scope}"


def cmd_activity(args, root: str, out: Emitter) -> int:
    obj, err = activity_payload(root, since=args.since, until=args.until, spec=args.spec,
                                actor=args.actor, team=args.team, area=args.area,
                                kind=args.kind, limit=args.limit)
    if err:
        return out.emit_err(args.json, err)
    if args.json:
        name = getattr(args, "contract", None)
        payload = envelope(obj, "activity", name) if name in CONTRACTS else obj
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0
    head = f"activity since {obj['since'] or 'the start'}" + \
        (f" until {obj['until']}" if obj["until"] else "") + f" ({obj['count']})"
    lines = [head] + [_line(e) for e in obj["events"]]
    if obj["omitted"]:
        lines.insert(1, f"  ({obj['hint']})")
    if obj["skipped"]:
        lines.append(f"  ({obj['skipped']} stored line(s) were not events and were skipped)")
    print("\n".join(lines) if obj["events"] or obj["omitted"] else f"{head}\n  no activity recorded")
    return 0



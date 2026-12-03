"""`roles` — the role policy over the write verbs and what the current actor may do (spec 756).

Reads `load_config` and the actor; opens no backend and writes nothing. `--contract
management/v1` wraps the payload as `rolePolicy`."""
from __future__ import annotations

from quenching.specs.commands.output import Emitter
from quenching.specs.commands.people import _emit
from quenching.specs.roles import ACTIONS, role_report


def _row_line(row: dict) -> str:
    verdict = "yes" if row["allowed"] else "no"
    why = f" ({row['why']})" if row["why"] else ""
    return (f"  {row['action']:<10} {', '.join(row['roles']) or '—':<28} you: {verdict}{why}"
            f"  — {', '.join(row['verbs'])}")


def cmd_roles(args, root: str, out: Emitter) -> int:
    action = getattr(args, "action", None)
    if action is not None and action not in ACTIONS:
        return out.emit_err(args.json, {"code": "sp-unknown-action", "exit": 2,
                                        "message": f"`{action}` is no action of the role "
                                                   f"policy ({', '.join(ACTIONS)})"})
    report = role_report(root, action)
    actor = report["actor"]
    who = (f"{actor['id']} ({', '.join(actor['roles']) or 'no roles'}) via {actor['via']}"
           if actor["id"] else ("ambiguous: " + ", ".join(actor["ambiguous"])
                                if actor["ambiguous"] else "no person of the directory"))
    head = [f"role policy: mode {report['mode']} · agents {report['agents']}",
            f"actor: {who}" + (" · agent run" if actor["agent"] else "")]
    if not report["directory"]:
        head.append("no people declared — every write is allowed (`specs.people`)")
    text = "\n".join(head + [_row_line(r) for r in report["actions"]])
    _emit(args, report, "rolePolicy", text)
    return 0

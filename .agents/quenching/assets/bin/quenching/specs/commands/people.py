"""`people`, `teams` and `whoami` — the store's directory and the current actor, read only.

Each reads `load_config` (the branch store's `quenching.json` under `backend: git`) and opens no
backend. `--contract management/v1` wraps the payload as `personList`, `teamList` or `actor`."""
from __future__ import annotations

import json

from quenching.specs.commands.output import Emitter
from quenching.specs.config import load_config
from quenching.specs.contract import CONTRACTS, envelope
from quenching.specs.directory import resolve_actor


def _emit(args, obj: dict, kind: str, text: str) -> None:
    name = getattr(args, "contract", None)
    if args.json:
        payload = envelope(obj, kind, name) if name in CONTRACTS else obj
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(text)


def _person_line(p: dict) -> str:
    handles = "  ".join(f"{k}: {v}" for k, v in p["handles"].items())
    return (f"  {p['id']}  {p['name']}  roles: {', '.join(p['roles']) or '—'}"
            + (f"  {handles}" if handles else ""))


def cmd_people(args, root: str, out: Emitter) -> int:
    cfg = load_config(root)
    people = cfg["people"]
    if args.role:
        people = [p for p in people if args.role in p["roles"]]
    if args.team:
        members = {m for t in cfg["teams"] if t["id"] == args.team for m in t["members"]}
        people = [p for p in people if p["id"] in members]
    text = "\n".join([f"people ({len(people)})"] + [_person_line(p) for p in people]) \
        if people else "no people declared — `specs.people` in the store's quenching.json"
    _emit(args, {"ok": True, "count": len(people), "people": people}, "personList", text)
    return 0


def cmd_teams(args, root: str, out: Emitter) -> int:
    teams = load_config(root)["teams"]
    lines = [f"teams ({len(teams)})"]
    for t in teams:
        lines.append(f"  {t['id']}  {t['name']}  members: {', '.join(t['members']) or '—'}"
                     + (f"  areas: {', '.join(t['areas'])}" if t.get("areas") else "")
                     + (f"  scale: {t['scale']}" if t.get("scale") else ""))
    text = "\n".join(lines) if teams else \
        "no teams declared — `specs.teams` in the store's quenching.json"
    _emit(args, {"ok": True, "count": len(teams), "teams": teams}, "teamList", text)
    return 0


def cmd_whoami(args, root: str, out: Emitter) -> int:
    """Exit 0 with or without an actor: not resolving one is an answer, not a refusal."""
    found = resolve_actor(root)
    if found["actor"]:
        text = f"{found['actor']['id']} ({found['actor']['name']}) — via {found['via']}"
    elif found["ambiguous"]:
        text = (f"ambiguous via {found['via']}: {', '.join(found['ambiguous'])} "
                "— set QUENCHING_ACTOR")
    else:
        text = "no person of the directory matches this identity — set QUENCHING_ACTOR"
    _emit(args, {"ok": True, **found}, "actor", text)
    return 0

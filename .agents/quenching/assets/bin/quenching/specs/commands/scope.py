"""`team`, `area`, `owner`, `assignees` and `areas` — who answers for a spec, and where it sits.

The four setters write ONE frontmatter key each, through the backend, in the mold of `cmd_field`:
no value reads (the declared value and the effective one `spec_scope` derives), a value writes
after checking it against the store's directory and areas, `--clear` removes the key. A person is
given by id or handle (or `@me`, the actor `resolve_actor` finds) and stored as the id. The git
store's write path turns each write into a `field` event that carries `team`/`area`.

`areas` reads `load_config` alone and opens no backend."""
from __future__ import annotations

import json

from quenching.specs.areas import (area_of_path, infer_area, resolve_person, spec_paths,
                                   spec_scope)
from quenching.specs.backends import open_backend
from quenching.specs.commands.output import Emitter, read_one
from quenching.specs.config import load_config
from quenching.specs.contract import CONTRACTS, envelope
from quenching.specs.directory import resolve_actor
from quenching.specs.parse.fields import (scalar_break, set_frontmatter_key,
                                          strip_frontmatter_keys)

SCOPE_FIELDS = ("team", "area", "owner", "assignees")


def _refuse(args, out: Emitter, code: str, message: str, **extra) -> int:
    out.emit(args.json, {"ok": False, "code": code, "field": args.field, "message": message,
                         **extra}, f"error: {message}")
    return 2


def _people_ids(cfg: dict, root: str, values: list[str]) -> tuple[list[str], list[str]]:
    """`(ids, unknown)`: each value resolved to a directory person's id."""
    people = cfg.get("people") or []
    known = {p["id"] for p in people}
    actor = resolve_actor(root, cfg)["actor"] if "@me" in values else None
    ids, unknown = [], []
    for value in values:
        found = resolve_person(value, people, actor)
        if found not in known:
            unknown.append(value)
        elif found not in ids:
            ids.append(found)
    return ids, unknown


def check_value(field: str, value: str, cfg: dict, root: str) -> tuple[object, dict | None]:
    """`(stored value, None)` or `(None, refusal)` for `value` written into `field` — the one
    check `new --team/--area` and the four setters share."""
    if field == "team":
        known = [t["id"] for t in cfg.get("teams") or []]
        if value not in known:
            return None, {"code": "sp-unknown-team", "given": value, "known": known,
                          "message": f"`{value}` is no team of the directory — declare it in "
                                     f"`specs.teams` (known: {', '.join(known) or 'none'})"}
        return value, None
    if field == "area":
        known = [a["id"] for a in cfg.get("areas") or []]
        if value not in known:
            return None, {"code": "sp-unknown-area", "given": value, "known": known,
                          "message": f"`{value}` is no area of the store — declare it in "
                                     f"`specs.areas` (known: {', '.join(known) or 'none'})"}
        return value, None
    values = [v.strip() for v in value.split(",") if v.strip()] if field == "assignees" \
        else [value]
    ids, unknown = _people_ids(cfg, root, values)
    if unknown or not ids:
        known = [p["id"] for p in cfg.get("people") or []]
        return None, {"code": "sp-unknown-person", "given": unknown or values, "known": known,
                      "message": f"{', '.join(unknown or values)}: no person of the directory "
                                 f"(by id, handle or @me) — known: {', '.join(known) or 'none'}"}
    return (ids if field == "assignees" else ids[0]), None


def _rendered(stored) -> str:
    if isinstance(stored, list):
        return "[" + ", ".join(json.dumps(v, ensure_ascii=False) for v in stored) + "]"
    return str(stored)


def cmd_scope_field(args, root: str, out: Emitter) -> int:
    """Read or set ONE of `team`/`area`/`owner`/`assignees`. `args.field` names it."""
    key = args.field
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    info, err = read_one(backend, args.spec, out)
    if err:
        return out.emit_err(args.json, err)
    cfg = load_config(root)
    current = info["frontmatter"].get(key) or None
    infer = getattr(args, "infer", False)
    clear = getattr(args, "clear", False)
    if sum(bool(x) for x in (args.value is not None, infer, clear)) > 1:
        return _refuse(args, out, "sp-scope-conflict",
                       "give a value, --infer or --clear — one of them")

    expect = getattr(args, "expect", None)
    if expect is not None and expect != (spec_scope(info, cfg)[key] or ""):
        return _refuse(args, out, "sp-team-changed",
                       "the team changed after it was read; nothing was written", id=info["id"])

    if args.value is None and not infer and not clear:
        scope = spec_scope(info, cfg)
        effective = scope[key]
        via = scope.get(f"{key}Via")
        obj = {"ok": True, "id": info["id"], key: current, "effective": effective}
        if key in ("team", "area"):
            obj["via"] = via
        if key == "area" and scope["areaCandidates"]:
            obj["candidates"] = scope["areaCandidates"]
        shown = ", ".join(effective) if isinstance(effective, list) else effective
        out.emit(args.json, obj, f"{info['id']} — {key}: {shown or '(none)'}"
                 + (f"  ({via})" if via else ""))
        return 0

    if clear:
        if current is not None:
            backend.write_spec(info, strip_frontmatter_keys(info["text"], (key,)))
        out.emit(args.json, {"ok": True, "id": info["id"], key: None, "previous": current},
                 f"{info['id']} — {key}: cleared" + (f"  (was {current})" if current else ""))
        return 0

    if infer:
        found = infer_area(cfg.get("areas") or [], spec_paths(info))
        if not found["area"]:
            return _refuse(args, out, "sp-area-not-inferred",
                           "no single area owns this spec's paths"
                           + (f" — candidates: {', '.join(found['candidates'])}"
                              if found["candidates"] else ""),
                           candidates=found["candidates"])
        value = found["area"]
    else:
        value = args.value.strip()
        bad = scalar_break(value)
        if bad or not value:
            return _refuse(args, out, "sp-bad-scalar", f"`{key}:` is one non-empty line — "
                                                       f"got {bad or 'nothing'}")
    stored, refusal = check_value(key, value, cfg, root)
    if refusal:
        out.emit(args.json, {"ok": False, "field": key, **refusal}, f"error: {refusal['message']}")
        return 2
    backend.write_spec(info, set_frontmatter_key(info["text"], key, _rendered(stored)))
    shown = ", ".join(stored) if isinstance(stored, list) else stored
    out.emit(args.json, {"ok": True, "id": info["id"], key: stored, "previous": current},
             f"{info['id']} — {key}: {shown}"
             + (f"  (was {current})" if current and current != stored else ""))
    return 0


def cmd_areas(args, root: str, out: Emitter) -> int:
    """The declared areas with their owning team; `--path` keeps the area(s) owning that path.
    `--contract management/v1` wraps the payload as `areaList`."""
    areas = load_config(root)["areas"]
    obj: dict = {"ok": True}
    path = getattr(args, "path", None)
    if path:
        owners = area_of_path(areas, path)
        areas = [a for a in areas if a["id"] in owners]
        obj["path"] = path
    obj.update({"count": len(areas), "areas": areas})
    if args.json:
        name = getattr(args, "contract", None)
        print(json.dumps(envelope(obj, "areaList", name) if name in CONTRACTS else obj,
                         indent=2, ensure_ascii=False))
        return 0
    if not areas:
        print(f"no area owns {path}" if path else
              "no areas declared — `specs.areas` in the store's quenching.json")
        return 0
    print(f"areas ({len(areas)})" + (f" owning {path}" if path else ""))
    for a in areas:
        print(f"  {a['id']}  team: {a.get('team') or '—'}  globs: {', '.join(a['globs'])}")
    return 0

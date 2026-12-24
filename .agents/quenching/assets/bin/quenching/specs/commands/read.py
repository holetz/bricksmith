"""The report verbs — `list`, `status`, and the write-only `export` dump.

Three readers over the same derivation: the whole front by folder and derived stage, ONE spec's
sections/records/gates, and the canonical markdown written to disk for the day an external
backend is lost."""
from __future__ import annotations

import json
import os

from quenching.common.config import load_config
from quenching.common.io import write_text
from quenching.specs import claims
from quenching.specs.areas import resolve_person, scope_matches, spec_scope
from quenching.specs.backends import open_backend
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.config import load_config as load_specs_config
from quenching.specs.contract import CONTRACTS, envelope
from quenching.specs.directory import resolve_actor
from quenching.specs.iterations import spec_plan
from quenching.specs.milestone_scope import load_scope
from quenching.specs.service import spec_service
from quenching.specs.commands.epic import cmd_epic_status, composition_view, open_rows, pr_states
from quenching.specs.completeness import derive
from quenching.specs.commands.output import Emitter, display_locator, front_fields, read_one
from quenching.specs.members import read_members
from quenching.specs.parse import PHASES, derive_info, spec_handle
from quenching.specs.parse.epics import (derive_composition, has_links, is_declared_epic,
                                         open_block, parse_items, presentation_level,
                                         unblock_command)
from quenching.specs.parse.records import (spec_item, spec_records, sweep_owed,
                                           unreadable_evidence, unreadable_reason)
from quenching.specs.parse.sections import (gate_report, ready_report, section_state,
                                            stray_headings)
from quenching.specs.parse.spec import LEGACY_PHASES, PHASE_DIRS, scan_phase
from quenching.specs.parse.tasks import (malformed_field, malformed_lines, malformed_tasks,
                                         spec_progress)
from quenching.specs.schema import canonical_headings, load_schema


def epic_meta(row_id, fm: dict) -> dict:
    """`epic` and `workItemType` as stored in frontmatter; absent is `null`. `epic` takes the
    identifier type of the row's `id`."""
    epic = fm.get("epic")
    epic = None if epic in (None, "") else str(epic).strip().lstrip("#") or None
    if epic is not None and isinstance(row_id, int) and epic.isdigit():
        epic = int(epic)
    wit = fm.get("workItemType")
    return {"epic": epic, "workItemType": None if wit in (None, "") else str(wit)}


DEFAULT_PAGE = 50


def _contracted(obj: dict, kind: str, args) -> dict:
    """The payload under the contract `--contract` names, or unchanged when none is asked."""
    name = getattr(args, "contract", None)
    return envelope(obj, kind, name) if name in CONTRACTS else obj


def _window(items: list, args) -> tuple[list, dict]:
    """The `--limit`/`--offset` slice and the paging keys the MCP's `specs_list` reports
    (`returned`, `offset`, `nextOffset`); no flag given → every item and no keys."""
    limit, offset = getattr(args, "limit", None), getattr(args, "offset", None)
    if limit is None and offset is None:
        return items, {}
    offset = offset or 0
    window = items[offset:offset + (limit if limit is not None else DEFAULT_PAGE)]
    end = offset + len(window)
    return window, {"returned": len(window), "offset": offset,
                    "nextOffset": end if end < len(items) else None}


SCOPE_FILTERS = ("team", "area", "owner", "assignee")
SCOPE_ROW = ("team", "teamVia", "area", "areaVia", "owner", "assignees")


def scope_filters(args, root: str, cfg: dict) -> dict:
    """The `--team/--area/--owner/--assignee` the caller gave, a person as its directory id
    (`@me` is the resolved actor); empty when none narrows. `next --front` shares it."""
    given = {k: getattr(args, k, None) for k in SCOPE_FILTERS}
    given = {k: v.strip() for k, v in given.items() if isinstance(v, str) and v.strip()}
    if not given:
        return {}
    people = cfg.get("people") or []
    actor = resolve_actor(root, cfg)["actor"] if "@me" in given.values() else None
    for key in ("owner", "assignee"):
        if key in given:
            given[key] = resolve_person(given[key], people, actor) or "@me"
    return given


def scope_row(scope: dict) -> dict:
    return {k: scope[k] for k in SCOPE_ROW}


PLAN_FILTERS = ("milestone", "project", "type")


def plan_filters(args, cfg: dict) -> dict:
    """The `--milestone`, `--project` and `--type` the caller gave, empty when none narrows.
    `cfg` is kept for the callers' signature."""
    given = {k: getattr(args, k, None) for k in PLAN_FILTERS}
    out = {k: v.strip() for k, v in given.items() if isinstance(v, str) and v.strip()}
    if getattr(args, "unplaced", False):
        out["unplaced"] = True
    return out


def _matches(info: dict, cfg: dict, flt: dict, pflt: dict, scope=None) -> bool:
    """`--milestone` keeps the specs in the milestone's scope, not only the ones citing it;
    `--type` those whose `workItemType` is that key, declared in the catalogue or not;
    `within` is the scope of `--project`, set by `project_scope`."""
    within = pflt.get("within")
    if within is not None and str(info["id"]) not in within:
        return False
    wanted = pflt.get("milestone")
    if wanted is not None and not (scope and scope.holds(wanted, info["id"])):
        return False
    free = pflt.get("free")
    if free is not None and str(info["id"]) not in free:
        return False
    kind = pflt.get("type")
    if kind is not None and str(info["frontmatter"].get("workItemType") or "") != kind:
        return False
    return scope_matches(spec_scope(info, cfg), **flt)


def project_scope(backend, cfg: dict, pflt: dict):
    """`(reach, refusal)` of the plan filters: the scope index they need, and for `--project` its
    ids put in `pflt["within"]`; a project unknown or unread is refused, never an empty answer."""
    ident = pflt.get("project")
    reach = load_scope(backend, cfg,
                       pflt.get("milestone") or ident or ("" if pflt.get("unplaced") else None))
    if pflt.get("unplaced"):
        pflt["free"], refusal = unplaced(backend, cfg, reach)
        if refusal:
            return reach, refusal
    if ident is None:
        return reach, None
    from quenching.specs.commands.projects import find_project   # deferred: the import budget
    item, refusal = find_project(backend, cfg, ident)
    if item is None:
        return reach, refusal
    pflt["within"] = set(reach.of_project(item))
    return reach, None


def unplaced(backend, cfg: dict, reach) -> tuple[set[str] | None, dict | None]:
    """`(ids, refusal)`: the open specs with no milestone, project or due, inherited ones
    included. A project nobody could read refuses, since its specs would pass as unplaced."""
    from quenching.specs.commands.projects import read_projects   # deferred: the import budget
    items, unreadable, short = read_projects(backend, cfg)
    if unreadable or short:
        return None, {"ok": False, "code": "sp-unplaced-unread", "exit": 2,
                      "unreadable": unreadable,
                      "message": "a project of the store could not be read, so which specs are "
                                 "unplaced is unknown (see `cq specs doctor`)"}
    held = {key for item in items for key in reach.of_project(item)}
    return {key for key, info in reach.infos.items()
            if info.get("phase") == "plans" and key not in held and not reach.for_spec(key)
            and spec_service(info, cfg, scope=reach)["due"] is None}, None


def plan_row(info: dict, cfg: dict, scope=None) -> dict:
    return {k: v for k, v in spec_plan(info, cfg, scope=scope).items() if k != "milestoneDue"}


def _agent_history(backend):
    """The `history` of `spec_service`: nothing is imported or read unless a spec records
    attention with no agent time fixed, and then once for every row."""
    held: list = []

    def one(info: dict) -> dict:
        if not held:
            from quenching.specs.commands.effort import agent_history
            held.append(agent_history(backend))
        return held[0](info)

    return one


def service_row(info: dict, cfg: dict, scope=None, history=None) -> dict:
    """The class of service and the effective due a listing row carries (spec 758), and, where
    attention is recorded, the numbers `rank` orders by."""
    service = spec_service(info, cfg, scope=scope, history=history)
    return {k: service[k] for k in ("classOfService", "due", "dueVia", "attention",
                                    "agentMinutes", "agentOrigin") if k in service}


def cmd_list(args, root: str, out: Emitter) -> int:
    no_fetch = getattr(args, "no_fetch", False)
    refusal = _no_fetch_refusal(args, root, None)
    if refusal:
        return out.emit_err(args.json, refusal)
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    refusal = _no_fetch_refusal(args, root, backend)
    if refusal:
        return out.emit_err(args.json, refusal)
    phase = scan_phase(getattr(args, "phase", None))
    cfg = load_specs_config(root)
    flt = scope_filters(args, root, cfg)
    pflt = plan_filters(args, cfg)
    reach = None
    history = _agent_history(backend)
    # `--json` is lean unless `--full` asks for the document-derived shape: the full front is
    # megabytes, and the MCP's `specs_list` is already lean.
    if getattr(args, "lean", False) or (args.json and not getattr(args, "full", False)):
        listed = backend.list_specs(phase, lean=True)
        infos: dict = {}
        if flt or pflt:
            # The native index carries no frontmatter: a scope or plan filter reads the documents.
            batch = backend.read_specs([s["id"] for s in listed])
            for s in listed:
                infos[s["id"]] = batch.get(str(s["id"])) or derive_info(s, "")
            reach, refusal = project_scope(backend, cfg, pflt)
            if refusal:
                return out.emit_err(args.json, refusal)
            listed = [s for s in listed if _matches(infos[s["id"]], cfg, flt, pflt, reach)]
        total = len(listed)
        listed, page = _window(listed, args)
        snap = claims.snapshot(root) if listed and not no_fetch else None
        rows = [{
            "id": s["id"], "title": s.get("title", ""), "phase": s["phase"],
            "state": s.get("state"), "path": display_locator(s["path"], root),
            "records": s.get("records", []),
            "claim": None if snap is None else claims.reading(snap, s["id"], s["phase"] == "archive"),
            **epic_meta(s["id"], {"epic": s.get("epic"), "workItemType": s.get("workItemType")}),
            # `null` where the backend's lean index carries no document to read it from.
            "level": s.get("level"),
            **({**scope_row(spec_scope(infos[s["id"]], cfg)), **plan_row(infos[s["id"]], cfg, reach),
                **service_row(infos[s["id"]], cfg, reach, history)}
               if infos else {}),
            **({"workItemType": epic_meta(s["id"], infos[s["id"]]["frontmatter"])["workItemType"]}
               if infos else {}),
        } for s in listed]
        unavailable = ["date", "stage", "outcome", "verification",
                       "ready", "sections", "tasks", "unreadable"]
        obj = {"ok": True, **front_fields(root), "lean": True, "count": total,
               "specs": rows, "unavailable": unavailable, **page}
        if args.json:
            print(json.dumps(_contracted(obj, "specList", args), indent=2, ensure_ascii=False))
            return 0
        print(f"specs — {backend.name} lean front ({len(rows)})")
        for row in rows:
            records = ", ".join(row["records"]) or "—"
            kind = f"  type: {row['workItemType']}" if row["workItemType"] else ""
            print(f"  {row['id']}  {row['title']}  [{row['phase']} · {row['state']}]  "
                  f"records: {records}{kind}\n    {row['path']}")
        print(f"  unavailable: {', '.join(unavailable)}")
        return 0
    specs = backend.list_specs(phase)
    if flt or pflt:
        # Filtered before the page is cut, so `count` and `nextOffset` describe the scope.
        batch = backend.read_specs([s["id"] for s in specs])
        reach, refusal = project_scope(backend, cfg, pflt)
        if refusal:
            return out.emit_err(args.json, refusal)
        specs = [s for s in specs if _matches(batch.get(str(s["id"])) or derive_info(s, ""),
                                              cfg, flt, pflt, reach)]
    total = len(specs)
    specs, page = _window(specs, args)
    from quenching.specs.cards import spec_tags   # deferred: cards imports the trackers
    rows, seen = [], {}
    snap = (claims.snapshot(root, max_age=claims.LIST_TTL)
            if specs and not no_fetch else None)
    # ONE batched read for the whole front: `read_spec` per spec re-lists the store each time.
    if not (flt or pflt):
        batch = backend.read_specs([s["id"] for s in specs])
        reach = load_scope(backend, cfg)
    for s in specs:
        # ASKED OF THE BACKEND, never of the path. This was the last command reading
        # `read_text(s["path"])` directly, which worked only because the files backend's
        # locator happens to be a filesystem path — against GitHub it is an issue URL, and
        # `list` would have reported every spec as empty rather than failing.
        info, rerr = batch.get(str(s["id"])), {}
        if info is None:
            # NO REFUSAL IS REACHABLE HERE ANY MORE, and the row is kept anyway. The ID came
            # from the listing, so it cannot be unknown, and two specs cannot share a native
            # ID — which is what retired `sp-ambiguous-slug` by construction. What survives
            # is a transport failure between the listing and this read; the row is derived
            # from an empty document so every field still comes from the one shared
            # derivation, and `unreadable` says so rather than letting the spec look empty.
            info, unreadable = derive_info(s, ""), (rerr or {}).get("code")
        else:
            unreadable = None
        checked, blocked, task_total = spec_progress(info)
        rows.append({
            "id": s["id"], "phase": s["phase"], "folder": s["folder"],
            "legacy": s["legacy"], "date": info["date"],
            "title": info["frontmatter"].get("title", ""),
            "stage": info["stage"],
            "tags": spec_tags(info),
            "claim": None if snap is None else claims.reading(snap, s["id"], s["phase"] == "archive"),
            "outcome": info["frontmatter"].get("outcome") or None,
            # The seven records, on every row. Without them a caller that wants the front's
            # rankings — `triage` reading `priority`, `status` narrating a spec's history —
            # has to open each file itself, which is a path read and so only works while the
            # backend happens to be `files`.
            "records": spec_records(info["frontmatter"]),
            "unreadable": unreadable,
            "tasks": {"checked": checked, "blocked": blocked, "total": task_total},
            **malformed_field(info),
            **_open_block(info),
            "path": display_locator(s["path"], root),
            **epic_meta(s["id"], info["frontmatter"]),
            "level": None if unreadable else presentation_level(info),
            **scope_row(spec_scope(info, cfg)),
            **plan_row(info, cfg, reach),
            **service_row(info, cfg, reach, history),
        })
        if s["phase"] == "plans":
            seen[str(s["id"])] = info
    mark_waits(backend, rows, seen)
    if args.json:
        obj = {"ok": True, **front_fields(root), "count": total, "specs": rows, **page}
        print(json.dumps(_contracted(obj, "specList", args), indent=2, ensure_ascii=False))
        return 0
    if not rows:
        print(f"no specs on the {backend.name} front")
        return 0
    print(f"specs — {backend.name} front ({len(rows)})")
    for folder in PHASE_DIRS:
        group = [r for r in rows if r["folder"] == folder]
        if not group:
            continue
        legacy = " (v2 — `cq specs migrate` folds it into plans/)" \
            if folder in LEGACY_PHASES else ""
        print(f"\n  {folder}/{legacy}")
        for r in group:
            prog = (f"  {r['tasks']['checked']}/{r['tasks']['total']}"
                    if r["tasks"]["total"] else "")
            blk = f" · {r['tasks']['blocked']} blocked" if r["tasks"]["blocked"] else ""
            if r.get("malformedTasks"):
                blk += f" · {len(r['malformedTasks'])} malformed (sp-task-malformed)"
            oc = f" · {r['outcome']}" if r["outcome"] else ""
            un = f" · {r['unreadable']} (nothing derived)" if r["unreadable"] else ""
            team = f" · {r['team']}" if r["team"] else ""
            kind = f" · {r['workItemType']}" if r["workItemType"] else ""
            print(f"    {r['date']}  {str(r['id']):<8} {r['title'][:44]:<44} "
                  f"[{r['stage']}]{prog}{blk}{oc}{kind}{team}{un}")
    return 0


def _next_phase(phase: str, schema: dict | None = None) -> str | None:
    seq = (schema or load_schema()).get("promote", {}).get("sequence", list(PHASES))
    return seq[seq.index(phase) + 1] if phase in seq and seq.index(phase) + 1 < len(seq) else None


def _no_fetch_refusal(args, root: str, backend) -> dict | None:
    """What `--no-fetch` refuses, for `status` and `list`. Without a backend: the config alone
    decides (opening a github backend resolves the repo through the API and writes its cache,
    and `--no-fetch` promises neither); with one: the local ref must already exist."""
    if not getattr(args, "no_fetch", False):
        return None
    if backend is None:
        cfg = load_config(root)
        declared_git = cfg.get("data", {}).get("backend") == "git"
        if not declared_git and not cfg.get("unknownBackend") \
                and cfg.get("provider") in ("github", "azure-boards"):
            return {"code": "sp-no-local-read", "exit": 2,
                    "message": f"--no-fetch needs the git store; the '{cfg['provider']}' backend has "
                               "no local copy to read, so it would have to use the network"}
        return None
    if not backend.has_local_ref():
        return {"code": "sp-no-local-ref", "exit": 2,
                "message": f"--no-fetch reads the local ref '{backend.tracking_ref}', which does not "
                           "exist here; run a command without --no-fetch once to fetch the store"}
    return None


def _claim(info: dict, root: str, snap: dict) -> dict | None:
    terminal = str(info["id"]) in snap["leases"]
    if terminal:
        # deferred: only a lease needs it, and `promote` imports this module
        from quenching.specs.commands.promote import closed
        terminal = closed(info, root)
    return claims.reading(snap, info["id"], terminal)


MAX_BRIEF = 20


def _brief_row(info: dict) -> dict:
    """The few facts a conductor triages on: stage, the stamped records and the ready verdict."""
    checked, blocked, total = spec_progress(info)
    ready = ready_report(info) if info["phase"] == "plans" else None
    return {"id": info["id"], "title": info["frontmatter"].get("title", ""),
            "phase": info["phase"], "stage": info["stage"],
            "records": [name for name, value in spec_records(info["frontmatter"]).items()
                        if value is not None],
            "ready": None if ready is None else bool(ready.get("ok")),
            "tasks": {"checked": checked, "blocked": blocked, "total": total}}


# Every top-level key of the `status` payload, so `--fields` refuses a typo even when no spec
# of the batch was found (`composition` exists only on a composite, `objectives` and `notes` only
# where the store holds one).
STATUS_FIELDS = ("ok", "id", "title", "phase", "folder", "legacy", "stage", "date", "verification",
                 "tags", "level", "records", "item", "ready", "sections", "strays", "tasks",
                 "promote", "team", "teamVia", "area", "areaVia", "owner", "assignees",
                 "areaCandidates", "milestone", "milestoneDue", "milestones", "service", "effort", "path", "pending",
                 "pendingReason", "claim", "composition", "objectives", "notes", "openBlock")


def _effort(info: dict, history=None) -> dict:
    """The spec's effort. With no record it is the constant "no basis", so a common `status`
    imports nothing for it. `history` comes only where `service` states an agent time, and stands
    where none is fixed, as it does there."""
    fm = info.get("frontmatter") or {}
    if fm.get("agentEffort") or fm.get("humanEffort"):
        from quenching.specs.effort import effort_of
        held = effort_of(info)
        if history and held["agent"]["minutes"] is None:
            return effort_of(info, {"agent": history(info)})
        return held
    none = dict.fromkeys(("origin", "by", "why", "date"))
    return {"agent": {"minutes": None, **none},
            "human": {**dict.fromkeys(("decide", "review", "act", "total")), **none}}


def _project(obj: dict, fields: list[str]) -> dict:
    """`id` and each dotted path as its own key; a path that leaves the objects reads null."""
    row = {"id": obj["id"]}
    for path in fields:
        value = obj
        for part in path.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        row[path] = value
    return row


def _parse_fields(args) -> tuple[list[str] | None, dict | None]:
    fields = list(dict.fromkeys(f.strip() for f in args.fields.split(",") if f.strip()))
    unknown = [f for f in fields if f.split(".")[0] not in STATUS_FIELDS]
    if unknown or not fields:
        return None, {"code": "sp-unknown-field", "exit": 2,
                      "message": f"unknown field(s) {', '.join(unknown) or '(none given)'}; the "
                                 f"top-level fields are {', '.join(STATUS_FIELDS)}",
                      "fields": list(STATUS_FIELDS)}
    if getattr(args, "epic", None) or getattr(args, "contract", None):
        return None, {"code": "sp-fields-conflict", "exit": 2,
                      "message": "pass --fields without --epic or --contract"}
    return fields, None


def _line(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _cmd_status_brief(args, root: str, out: Emitter, fields: list[str] | None) -> int:
    """`status --specs a,b,…` — one summary row per spec from ONE store read; an id the store
    lacks is a row with `found: false`, never a refusal of the others."""
    ids = list(dict.fromkeys(s.strip().lstrip("#") for s in args.specs.split(",") if s.strip()))
    if not ids or len(ids) > MAX_BRIEF:
        return out.emit_err(args.json, {"code": "sp-bad-specs", "exit": 2,
                                        "message": f"--specs takes 1 to {MAX_BRIEF} spec ids"})
    if args.spec or getattr(args, "epic", None):
        return out.emit_err(args.json, {"code": "sp-epic-conflict", "exit": 2,
                                        "message": "pass --specs alone, without --spec or --epic"})
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    got = backend.read_specs(ids)
    if fields:
        no_fetch = getattr(args, "no_fetch", False)
        snap = None if no_fetch or not any(f.split(".")[0] == "claim" for f in fields) \
            else claims.snapshot(root)
        history = _agent_history(backend)
        rows = [_project(_status_object(got[i], backend, root, snap, history), fields) if got.get(i)
                else {"id": i, "found": False} for i in ids]
        # one JSON document, one spec per line
        print('{"ok":true,"specs":[\n' + ",\n".join(map(_line, rows)) + "\n]}")
        return 0
    rows = [_brief_row(got[i]) if got.get(i) else {"id": i, "found": False} for i in ids]
    obj = {"ok": True, "specs": rows}
    if args.json:
        print(json.dumps(out.announced(obj), indent=2, ensure_ascii=False))
        return 0
    print(out.receipt_line(), end="")
    for row in rows:
        if row.get("found") is False:
            print(f"{row['id']} — not found")
            continue
        t = row["tasks"]
        print(f"{row['id']} [{row['stage']}] {t['checked']}/{t['total']} "
              f"records: {', '.join(row['records']) or '-'} — {row['title']}")
    return 0


def _notes(backend, spec_id) -> dict:
    """`{notes: {open, answers}}`, or `{}`. The notes module is imported only when the store
    holds a note, so a store without one costs `status` no module."""
    try:
        texts = backend.read_log("notes")
    except BackendRefusal:
        return {}
    if not texts:
        return {}
    from quenching.specs.notes import spec_summary
    summary = spec_summary(texts, spec_id)
    return {"notes": summary} if summary else {}


def _steps(backend, spec_id) -> dict:
    """`{steps: [...]}`, or `{}`: the human steps the spec waits for (`proposed`, `open`) and the
    closed ones with what came of them. The module is imported only when the store holds a step."""
    read = getattr(backend, "read_elements", None)     # never raises; only the git store has it
    if not read or not (any(read("step")) or backend.element_refusals.get("step")):
        return {}
    from quenching.specs.commands.steps import steps_of, unread_note
    from quenching.specs.steps import brief
    held = [brief(item) for item in steps_of(backend, spec_id)]
    return {**({"steps": held} if held else {}), **unread_note(backend, True)}


def mark_waits(backend, rows: list[dict], infos: dict[str, dict]) -> None:
    """`waitsFor` on each row of an open spec that waits for a human step."""
    read = getattr(backend, "read_elements", None)
    if not infos or not read or not read("step")[0]:
        return
    from quenching.specs.commands.steps import waits_by_spec
    waits = waits_by_spec(backend, infos)
    for row in rows:
        if str(row["id"]) in infos and str(row["id"]) in waits:
            row["waitsFor"] = waits[str(row["id"])]


def _open_block(info: dict) -> dict:
    """`{openBlock: {reason, close}}`, or `{}`."""
    why = open_block(info)
    return {} if why is None else {"openBlock": {"reason": why, "close": unblock_command(info["id"])}}


def _objectives(backend, cfg: dict) -> dict:
    """`{objectives: n}`, or `{}` with none: a flow reads `okrs` only when the key is there. An
    element git cannot give or read keeps the key, so `okrs` is run and says why."""
    read = getattr(backend, "read_elements", None)     # never raises; only the git store has it
    held, unreadable = read("okr") if read else ([], [])
    declared = cfg.get("okrs")
    declared = declared if isinstance(declared, list) else []
    ids = {e["id"] for e in held} | {str(e.get("id")) for e in declared if isinstance(e, dict)}
    refused = bool(read) and bool(backend.element_refusals.get("okr"))
    count = len(ids) + len(unreadable)
    return {"objectives": count} if count or refused else {}


def _status_object(info: dict, backend, root: str, snap: dict | None, history=None) -> dict:
    """One spec's whole `status` payload; `snap` is the claims snapshot, None to skip the claim."""
    comp = derived = None
    if has_links(info) or is_declared_epic(info):
        # `status` answers the composition question when the document asks it, without
        # replacing the task/records half: a composite is also a spec that is developed,
        # approved and executed, and its consumers read those fields here.
        ids = [i["spec"] for i in parse_items(info) if i["spec"]]
        members_state, unreadable = read_members(backend, ids, root)
        derived = derive(backend, info, members_state, unreadable, root,
                         pr_states(members_state, root))
        if derived["ready"]:
            from quenching.specs.commands.steps import unheld
            # No snapshot under `--no-fetch`: an empty one, so nothing is fetched for it.
            ready = unheld(backend, root, derived["ready"], snap or {"leases": {}})[0]
            derived = {**derived, "ready": ready}
        comp = composition_view(info, derived)
    checked, blocked, total = spec_progress(info)
    dest = _next_phase(info["phase"])
    gates = gate_report(info, dest) if dest else None
    # `gate_report` measures SECTIONS — the entry gate of the destination folder — and `promote`
    # applies a second condition on top of it that lives nowhere else: archiving with `done` refuses
    # while any task is unticked, blocked `[!]` included. Reported as sections alone, this block said
    # `ok: true` for a spec `promote --outcome done` then refused (exit 2), and this command's own
    # description calls itself "an honest dry run before a sweep is authorized" — so the dry run has
    # to carry the same condition the real verb does. `openTasks` is the same shape `promote`'s
    # refusal payload emits, so a caller reads one vocabulary for both.
    if gates and dest == "archive":
        gates["openTasks"] = [{"id": t["id"], "text": t["text"], "state": t["state"]}
                              for t in open_rows(info, derived)[0]]
        gates["malformedTasks"] = malformed_tasks(info["text"])
        gates["unswept"] = sweep_owed(info["frontmatter"])
        # `promote --outcome done` refuses a record it cannot read (`sp-record-unreadable`).
        gates["unreadable"] = (unreadable_evidence(info)
                               or unreadable_reason(info, "approved", "swept"))
        gates["ok"] = (gates["ok"] and not gates["openTasks"] and not gates["malformedTasks"]
                       and not gates["unswept"] and not gates["unreadable"])
        if (why := open_block(info)) is not None:     # `promote` refuses `sp-open-block`
            gates.update(openBlock=why, ok=False)
    from quenching.specs.cards import spec_tags   # deferred: cards imports the trackers
    ready = ready_report(info) if info["phase"] == "plans" else None
    sections = [{"heading": h, "state": section_state(info["sections"], h)}
                for h in canonical_headings()]
    records = spec_records(info["frontmatter"])
    specs_cfg = load_specs_config(root)
    scope = spec_scope(info, specs_cfg)
    reach = load_scope(backend, specs_cfg)
    plan = spec_plan(info, specs_cfg, scope=reach)
    history = history or _agent_history(backend)
    service = spec_service(info, specs_cfg, scope=reach, history=history)
    obj = {
        "ok": True, "id": info["id"], "title": info["frontmatter"].get("title", ""),
        # The one line that answers "what is this spec" without opening it.
        "phase": info["phase"], "folder": info["folder"], "legacy": info["legacy"],
        "stage": info["stage"],
        "date": info["date"], "verification": info["verification"], "tags": spec_tags(info),
        "level": presentation_level(info),
        # every human-judgment record in one place and in schema order, so `conclude` and
        # `continue` read state instead of re-parsing the file
        "records": records,
        # The tracker item the spec provably owns, or null (`cards.spec_item`): the one fact
        # `pr-create` reads for `Closes #<n>` / `work_item`, never its own guess from `path`.
        "item": spec_item(info, backend.name),
        "ready": ready,
        "sections": sections,
        "strays": stray_headings(info["sections"]),
        "tasks": {"checked": checked, "blocked": blocked, "total": total,
                  "blockedTasks": [{"id": t["id"], "text": t["text"], "reason": t["reason"]}
                                   for t in info["tasks"] if t["blocked"]],
                  "subjects": [{"id": t["id"], "subject": t["subject"]}
                               for t in info["tasks"] if t["subject"]],
                  "commits": [{"id": t["id"], "commit": t["commit"]}
                              for t in info["tasks"] if t["commit"]]},
        "promote": gates,
        # Who answers for it and where it sits — declared, or derived (spec 752).
        **scope_row(scope), "areaCandidates": scope["areaCandidates"],
        # Which milestone it delivers (spec 753; no iteration since 2613).
        **plan,
        # The class of service, the effective due and the WSJF drafted from them (spec 758).
        "service": service,
        # Agent time and human attention, side by side and never summed.
        "effort": _effort(info, history if "attention" in service else None),
        "path": display_locator(info["path"], root),
        # The questions still open on it and the replies it received; absent when none.
        **_notes(backend, info["id"]),
        **_steps(backend, info["id"]),
        **_open_block(info),
        **_objectives(backend, specs_cfg),
        **_pending(backend),
        # The reservation another machine may hold; `--no-fetch` promises no network, so none.
        "claim": None if snap is None else _claim(info, root, snap),
    }
    if comp:
        obj["level"] = comp.pop("level")
        obj["composition"] = comp
    return obj


def cmd_status(args, root: str, out: Emitter) -> int:
    fields = None
    if getattr(args, "fields", None) is not None:
        args.json = True  # who asks for fields wants the values
        fields, refusal = _parse_fields(args)
        if refusal:
            return out.emit_err(args.json, refusal)
    if getattr(args, "specs", None):
        return _cmd_status_brief(args, root, out, fields)
    if getattr(args, "epic", None):
        if args.spec:
            return out.emit_err(args.json, {"code": "sp-epic-conflict", "exit": 2,
                                            "message": "pass --epic or --spec, not both"})
        return cmd_epic_status(args, root, out)
    if not args.spec:
        return out.emit_err(args.json, {"code": "sp-no-target", "exit": 2,
                                        "message": "pass --spec <id>, or --epic <id>"})
    no_fetch = getattr(args, "no_fetch", False)
    refusal = _no_fetch_refusal(args, root, None)
    if refusal:
        return out.emit_err(args.json, refusal)
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    refusal = _no_fetch_refusal(args, root, backend)
    if refusal:
        return out.emit_err(args.json, refusal)
    info, err = read_one(backend, args.spec, out)
    if err:
        return out.emit_err(args.json, err)
    obj = _status_object(info, backend, root, None if no_fetch else claims.snapshot(root))
    if fields:
        print(_line(_project(out.announced(obj), fields)))
        return 0
    if args.json:
        print(json.dumps(_contracted(out.announced(obj), "specStatus", args), indent=2,
                         ensure_ascii=False))
        return 0
    scope = plan = obj
    service, sections, records, ready = (obj["service"], obj["sections"], obj["records"],
                                         obj["ready"])
    checked, blocked, total = (obj["tasks"][k] for k in ("checked", "blocked", "total"))
    comp, gates, dest = obj.get("composition"), obj["promote"], _next_phase(info["phase"])
    print(out.receipt_line(), end="")
    print(f"{info['id']} — {obj['title']}")
    print(f"  {obj['path']}  [{info['stage']}]  "
          f"verification: {info['verification']}")
    held_scope = [f"{k} {scope[k]}" + (f" ({scope[k + 'Via']})" if scope.get(k + "Via") else "")
                  for k in ("team", "area", "owner") if scope[k]]
    if scope["assignees"]:
        held_scope.append(f"assignees {', '.join(scope['assignees'])}")
    if held_scope:
        print(f"  scope: {' · '.join(held_scope)}")
    elif scope["areaCandidates"]:
        print(f"  scope: area undecided between {', '.join(scope['areaCandidates'])}")
    held_plan = []
    if plan["milestone"]:
        held_plan.append(f"milestone {plan['milestone']}"
                         + (f" (due {plan['milestoneDue']})" if plan["milestoneDue"] else ""))
    if held_plan:
        print(f"  plan: {' · '.join(held_plan)}")
    if service["classVia"] != "default" or service["due"] or service["costOfDelay"]:
        held = [service["classOfService"]]
        if service["due"]:
            held.append(f"due {service['due']} ({service['dueVia']}"
                        + (f", {service['dueState']}" if service["dueState"] else "") + ")")
        if service["wsjf"] is not None:
            held.append(f"WSJF {service['wsjf']} = {service['costOfDelay']}/"
                        f"{service['jobSize']} ({service['jobSizeVia']})")
        print(f"  service: {' · '.join(held)}")
    if any(obj["effort"][k]["origin"] for k in ("agent", "human")):
        from quenching.specs.effort import effort_line
        print(f"  effort: {effort_line(obj['effort'])}")
    if total:
        print(f"  tasks: {checked}/{total} complete" +
              (f" · {blocked} blocked" if blocked else ""))
    if comp:
        p = comp["progress"]
        print(f"  composition: {obj['level']} · {p['done']}/{p['total']} member(s) done"
              + (f" · {p['ready']} ready" if p["ready"] else "")
              + (f" · {p['blocked']} held" if p["blocked"] else ""))
        for g in comp["groups"]:
            print(f"    {g['title'] or '(no group)'}: {g['done']}/{g['total']} done")
        for b in comp["blocked"]:
            print(f"    [{b['status']}] {b['label']} spec {b['spec']}: {'; '.join(b['reasons'])}")
    for line in malformed_lines(info):
        print(f"  {line}")
    for s in sections:
        mark = {"filled": "✓", "empty": "!", "absent": "·"}[s["state"]]
        print(f"    {mark} ## {s['heading']}")
    for row in obj.get("steps", ()):
        from quenching.specs.steps import HOLDING, said
        print(f"  waits for: {said(row)}" if row["state"] in HOLDING
              else f"  step {row['id']} {row['state']}: {row.get('result')}")
    if held := obj.get("openBlock"):
        print(f"  blocked: {held['reason']} — once answered: `{held['close']}`")
    if obj.get("stepsUnread"):
        print(f"  warning: {obj['stepsUnread']['message']}")
    if obj["strays"]:
        print(f"  strays: {', '.join(obj['strays'])}")
    if obj.get("notes"):
        from quenching.specs.notes import line_of
        if obj["notes"].get("skipped"):
            print(f"  notes: {obj['notes']['skipped']} stored line(s) could not be read")
        for key, label in (("open", "open question"), ("answers", "answer")):
            for note in obj["notes"][key]:
                print(f"  {label}: {line_of(note)}")
    if ready:
        if not ready["ok"]:
            print(f"  ready gate: missing {', '.join(ready['missing'] + ready['malformed'])}")
        elif not records.get("approved"):
            print("  ready gate: met — not approved (execute stamps `approved:` inline)")
        else:
            print(f"  ready gate: met · approved {records['approved']}")
    held = [(k, v) for k, v in records.items() if v]
    if held:
        print("  records:")
        for k, v in held:
            if isinstance(v, dict):
                v = ", ".join(f"{kk}: {vv}" for kk, vv in v.items())
            print(f"    {k + ':':<10} {v}")
    if obj["claim"]:
        c = obj["claim"]
        print(f"  claim: {c['holder']}" + (f" ({c['label']})" if c["label"] else "")
              + f" · {'live' if c['live'] else 'not live'} · expires {c['expires']}"
              + (" · mine" if c["mine"] else ""))
    if obj["pending"] == "unknown":
        print(f"  pending: unknown — {obj['pendingReason']}")
    elif obj["pending"]:
        artifacts = len(obj["pending"]["artifacts"])
        counted = f"{len(obj['pending']['specs'])} spec(s)"
        if artifacts:
            counted += f" and {artifacts} artifact(s)"
        print(f"  pending: {counted} with unsent local writes since "
              f"{obj['pending']['since']} — `cq specs push` sends them")
    if obj["tasks"]["subjects"]:
        print(f"  subjects: {len(obj['tasks']['subjects'])} task(s) carry one")
    if obj["tasks"]["commits"]:
        print(f"  commits: {len(obj['tasks']['commits'])} task(s) carry an older sha")
    if gates:
        if gates["ok"]:
            print(f"  promote → {dest}/: ready")
        else:
            if gates["missing"]:
                print(f"  promote → {dest}/: missing {', '.join(gates['missing'])}")
            if gates["malformed"]:
                print(f"  promote → {dest}/: empty (malformed) {', '.join(gates['malformed'])}")
            if gates.get("openTasks"):
                print(f"  promote → {dest}/: {len(gates['openTasks'])} task(s) or member(s) still "
                      f"open — `--outcome done` refuses, `--outcome abandoned` does not")
            if gates.get("malformedTasks"):
                print(f"  promote → {dest}/: {len(gates['malformedTasks'])} line(s) of ## Tasks "
                      f"carry a task box not written as `- [ ] ` — `--outcome done` "
                      f"refuses; `cq specs validate --spec {obj['id']}` names them")
            if gates.get("openBlock"):
                print(f"  promote → {dest}/: open block — `--outcome done` refuses, "
                      f"`--outcome abandoned` does not")
            if gates.get("unreadable"):
                print(f"  promote → {dest}/: {gates['unreadable']}")
            if gates.get("unswept"):
                print(f"  promote → {dest}/: no `swept` record — `--outcome done` refuses")
    return 0


def _pending(backend) -> dict:
    """`{pending}`: the git store's unsent local writes, `{specs, artifacts, since}`, or None
    (nothing pending, or a tracker backend). When git does not say, `pending` is `unknown` and
    `pendingReason` tells why."""
    try:
        state = getattr(backend, "pending_state", lambda: None)()
    except BackendRefusal as refused:
        return {"pending": "unknown", "pendingReason": refused.err["message"]}
    return {"pending": {"specs": state["specs"], "artifacts": state.get("artifacts") or [],
                        "since": state["since"]} if state else None, "pendingReason": None}


def cmd_export(args, root: str, out: Emitter) -> int:
    """Dump the canonical markdown of one spec, or every spec, to disk — write-only.

    THE MITIGATION `## Risks` NAMES FOR LOSING AN EXTERNAL BACKEND, AND NOTHING MORE. Nothing
    in this tool reads the dump back and nothing keeps it in sync with the backend, so it is
    never a second store — a stale copy on disk cannot silently outrank the backend the way a
    cache could. `info["text"]` is the same canonical document every other command derives
    from and shows under `show --full`; this command only adds the write to disk."""
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    ids = [s["id"] for s in backend.list_specs()] if args.all else [args.spec]
    written = []
    for spec_id in ids:
        info, rerr = backend.read_spec(spec_id)
        if rerr:
            return out.emit_err(args.json, rerr)
        # `<id>-<handle>.md`, the same cosmetic name `next` gives the branch. The ID leads so
        # the dump sorts and resolves the way the backend does; the handle rides along so a
        # directory of 157 files reads as titles rather than as numbers. Nothing reads this
        # name back — the dump is a mitigation, never a second store.
        name = spec_handle(info["id"], str(info["frontmatter"].get("title") or ""))
        dest = os.path.join(args.out, info["folder"], f"{name}.md")
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        write_text(dest, info["text"])
        written.append(dest)
    obj = {"ok": True, "out": args.out, "count": len(written), "files": written}
    human = f"exported {len(written)} spec(s) to {args.out}/\n" + \
            "\n".join(f"  {w}" for w in written)
    out.emit(args.json, obj, human)
    return 0

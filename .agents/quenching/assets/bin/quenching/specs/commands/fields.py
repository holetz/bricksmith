"""The frontmatter writers — `verification`, the four state fields, and the records.

Three verbs that write ONE declared key each, through the backend and never by editing a path:
the verification policy (a declared scalar with a closed value set), `tags`/`assignee`/`start`/
`target` (state a backend reassembles on read), and the schema's records (judgments with their
own `writtenBy`/`writeOnce` rules)."""
from __future__ import annotations

import datetime
import json

from quenching.common.config import GitFlowRefusal
from quenching.common.workspace import CQ
from quenching.specs.backends import open_backend
from quenching.specs.commands.output import Emitter, read_one
from quenching.specs.config import load_config, resolve_type_key
from quenching.specs.parse import derive_info
from quenching.specs.parse.epics import (DECLARED_LEVELS, declared_level, is_declared_epic,
                                         presentation_level)
from quenching.specs.parse.fields import (drop_frontmatter_record, scalar_break,
                                          set_frontmatter_key,
                                          set_frontmatter_record, set_frontmatter_title,
                                          set_heading_title, strip_frontmatter_keys)
from quenching.specs.parse.records import record_keys, unreadable_reason
from quenching.specs.parse.sections import (approval_changes, approval_version, filled_bodies,
                                            is_approval_version, ready_report)
from quenching.specs.schema import (DEFAULT_VERIFICATION, MERGE_NO_PR_STRATEGIES,
                                    VERIFICATION_POLICIES, load_schema)

RUN_VERDICTS = ("pass", "fail")


def cmd_verification(args, root: str, out: Emitter) -> int:
    """Read ONE spec's verification policy, or set it — through the backend, after capture.

    THE ONLY WRITER USED TO BE `new --verification`, and that is the one moment nobody has an
    opinion: the policy answers how long THIS repo's suite takes and whether a section is the
    smallest safe unit, which is what `/quenching-specs develop`'s gate bank exists to ask.
    With no writer after capture that bank could only land its answer by editing the
    frontmatter by hand — which needs a file, and an external backend has none. So under
    `github` the policy was decidable exactly once, before anyone knew the answer, and
    unchangeable afterwards.

    It is NOT a `record`: the seven records are `{field: value}` judgments with their own
    write-once rules, and this is a declared scalar with a closed value set. Folding it into
    `record` would have meant inventing a one-field record and a `value=` field name for it."""
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    info, err = read_one(backend, args.spec, out)
    if err:
        return out.emit_err(args.json, err)
    declared = str(info["frontmatter"].get("verification", "")).strip().lower()

    if not args.policy:
        out.emit(args.json,
                 {"ok": True, "id": info["id"], "verification": info["verification"],
                  "declared": declared or None, "default": DEFAULT_VERIFICATION},
                 f"{info['id']} — verification: {info['verification']}"
                 + ("" if declared else "  (the default — nothing declared)"))
        return 0

    policy = args.policy.strip().lower()
    if policy not in VERIFICATION_POLICIES:
        out.emit(args.json,
                 {"ok": False, "code": "sp-bad-verification", "id": info["id"],
                  "given": args.policy, "policies": list(VERIFICATION_POLICIES),
                  "message": f"'{args.policy}' is not one of "
                         f"{', '.join(VERIFICATION_POLICIES)}"},
                 f"error: '{args.policy}' is not one of {', '.join(VERIFICATION_POLICIES)}")
        return 2
    backend.write_spec(info, set_frontmatter_key(info["text"], "verification", policy))
    out.emit(args.json,
             {"ok": True, "id": info["id"], "verification": policy,
              "previous": declared or None},
             f"{info['id']} — verification: {policy}"
             + (f"  (was {declared})" if declared and declared != policy else ""))
    return 0


def cmd_level(args, root: str, out: Emitter) -> int:
    """Read ONE spec's level, declare it (`level <id> epic`) or withdraw it (`--clear`).

    Only `epic` is declarable: a feature and a story are read off the composition."""
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    info, err = read_one(backend, args.spec, out)
    if err:
        return out.emit_err(args.json, err)
    current = declared_level(info) or None
    clear = getattr(args, "clear", False)
    if args.value is not None and clear:
        message = "give a value or --clear — one of them"
        out.emit(args.json, {"ok": False, "code": "sp-scope-conflict", "id": info["id"],
                             "message": message}, f"refused: {message}")
        return 2
    if args.value is not None and args.value not in DECLARED_LEVELS:
        message = (f"'{args.value}' is not a declarable level — only `epic` is; a feature and a "
                   "story are read off the composition")
        out.emit(args.json, {"ok": False, "code": "sp-bad-level", "id": info["id"],
                             "given": args.value, "levels": list(DECLARED_LEVELS),
                             "message": message}, f"refused: {message}")
        return 2
    if clear and current is not None:
        text = strip_frontmatter_keys(info["text"], ("level",))
    elif args.value is not None and args.value != current:
        text = set_frontmatter_key(info["text"], "level", args.value)
    else:
        text = None
    if text is not None:
        backend.write_spec(info, text)
        info = derive_info(info, text)
    declared = declared_level(info) or None
    level = presentation_level(info)
    out.emit(args.json, {"ok": True, "id": info["id"], "declared": declared, "level": level,
                         "previous": current},
             f"{info['id']} — level: {level}" + ("  (declared)" if declared else ""))
    return 0


def cmd_title(args, root: str, out: Emitter) -> int:
    """Read ONE spec's `title`, or set it — quoted when the text needs it, through the backend.

    The repair path for a `title` an older `new` stamped unquoted: a ` #` read as a comment
    erased it, and nothing else writes the key. The write keeps the first `title:` line's place
    and drops later ones, which is what a corrupted file carries."""
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    info, err = read_one(backend, args.spec, out)
    if err:
        return out.emit_err(args.json, err)
    current = str(info["frontmatter"].get("title") or "")
    if args.title is None:
        out.emit(args.json, {"ok": True, "id": info["id"], "title": current or None},
                 f"{info['id']} — title: {current or '(none)'}")
        return 0
    title = args.title.strip()
    bad = scalar_break(title)
    if not title or bad:
        message = ("a title is one non-empty line with no control character"
                   + (f" — got {bad}" if bad else ""))
        out.emit(args.json,
                 {"ok": False, "code": "sp-bad-title", "id": info["id"], "char": bad,
                  "message": message},
                 f"error: {message}")
        return 2
    backend.write_spec(info, set_heading_title(set_frontmatter_title(info["text"], title),
                                               current, title))
    out.emit(args.json,
             {"ok": True, "id": info["id"], "title": title, "previous": current or None},
             f"{info['id']} — title: {title}")
    return 0


def cmd_type(args, root: str, out: Emitter) -> int:
    """Read ONE spec's `workItemType`, set it to a key of `workItemTypes`, or `--clear` it —
    through the backend. The value passes the same check as `new --type`; the item's type in a
    tracker is left as it is."""
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    info, err = read_one(backend, args.spec, out)
    if err:
        return out.emit_err(args.json, err)
    current = str(info["frontmatter"].get("workItemType") or "") or None
    clear = getattr(args, "clear", False)
    if args.value is not None and clear:
        message = "give a value or --clear — one of them"
        out.emit(args.json, {"ok": False, "code": "sp-scope-conflict", "id": info["id"],
                             "message": message}, f"error: {message}")
        return 2
    if args.value is None and not clear:
        out.emit(args.json, {"ok": True, "id": info["id"], "workItemType": current},
                 f"{info['id']} — type: {current or '(none)'}")
        return 0
    value = None
    if not clear:
        value, refusal = resolve_type_key(load_config(root), args.value.strip())
        if refusal:
            return out.emit_err(args.json, refusal)
    if value != current:
        text = strip_frontmatter_keys(info["text"], ("workItemType",)) if value is None \
            else set_frontmatter_key(info["text"], "workItemType", value)
        backend.write_spec(info, text)
    obj = {"ok": True, "id": info["id"], "workItemType": value, "previous": current}
    out.emit(args.json, obj, f"{info['id']} — type: {value or 'cleared'}"
             + (f"  (was {current})" if current and current != value else ""))
    return 0


def _release_work_refusal(root: str, work: str) -> dict | None:
    """Why `branch.work` may not be `work`, or `None` when it may.

    Under the integration flow the primary only receives the promote, so a checkout standing on it
    is not isolated: adopting it would build the spec straight onto the release branch."""
    from quenching.git.base import branch_flow   # deferred: `quenching.git` imports `cmd_record`

    try:
        flow = branch_flow(root)
    except GitFlowRefusal as exc:
        return {**exc.err, "work": work}   # unreadable is never "not the release branch"
    primary = flow["releaseBranch"]
    if flow["flow"] != "integration" or work != primary:
        return None
    return {"code": "sp-record-branch-release", "work": work, "base": flow["base"],
            "releaseBranch": primary,
            "message": f"`{primary}` is the release branch and never a spec's work ref — cut a "
                       f"worktree from `origin/{flow['base']}` (`/quenching-git branch <id>`)"}


def record_field_value_error(rspec: dict, k: str, v: str) -> str | None:
    """The one per-field value rule: a field declaring `levels:` admits only those.

    `priority.complexity` is the first field to declare one — the scale the orchestrator
    derives the gears plan from — but the rule is generic: a field without a `levels:`
    block stays unrestricted, exactly as every field was before this one. `writtenBy` on
    the block is the schema's declaration of who may write the field, read by the command
    bodies that call `record`; the tool itself cannot know who calls it, so the value rule
    is the only half it enforces."""
    fspec = rspec.get(k)
    if isinstance(fspec, dict) and fspec.get("levels") and v not in fspec["levels"]:
        return (f"`{k}:` must be one of {', '.join(fspec['levels'])} — got '{v}'")
    return None


def parse_field_date(value: str) -> str | None:
    """`value` as an ISO date, or `None` — REAL calendar validation, not a digit-shaped
    regex: `^\\d{4}-\\d{2}-\\d{2}$` accepts `2026-13-99`, which `date.fromisoformat` refuses."""
    try:
        return datetime.date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def cmd_field(args, root: str, out: Emitter) -> int:
    """Read or set ONE declared scalar — `tags`/`assignee`/`start`/`target`/`end` —
    through the backend. The ONE deterministic verb `## Design` requires for each: an agent
    (or a human) may choose WHAT to write, a tag from `tagCatalog`, an assignee or a date,
    but never HOW. `args.field` is set by the subparser that dispatched here.

    **Not all of them are `FIELD_KEYS`.** That tuple is the four with a faithful native
    counterpart, and it drives `carry_forward_fields` and the azure backend's
    `strip_frontmatter_keys` — the keys STORED natively and therefore stripped from the
    None of them is a `record`: these are state, not a judgment with a `writtenBy`/`writeOnce`
    rule of its own — `cmd_verification` argues the same distinction for the one scalar that
    came before them."""
    key = args.field
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    info, err = read_one(backend, args.spec, out)
    if err:
        return out.emit_err(args.json, err)
    current = info["frontmatter"].get(key)

    if args.value is None:
        out.emit(args.json, {"ok": True, "id": info["id"], key: current},
                 f"{info['id']} — {key}: {current if current else '(none)'}")
        return 0

    bad = scalar_break(args.value)
    if bad:
        message = f"`{key}:` carries no line break or control character — got {bad}"
        out.emit(args.json, {"ok": False, "code": "sp-bad-scalar", "field": key, "char": bad,
                             "message": message},
                 f"error: {message}")
        return 2
    if key == "tags":
        items = [t.strip() for t in args.value.split(",") if t.strip()]
        rendered = "[" + ", ".join(json.dumps(t, ensure_ascii=False) for t in items) + "]"
        stored: object = items
    elif key in ("start", "target", "end"):
        value = parse_field_date(args.value.strip())
        if value is None:
            out.emit(args.json, {"ok": False, "code": f"sp-bad-{key}", "given": args.value,
                                 "message": f"'{args.value}' is not a real YYYY-MM-DD date"},
                     f"error: '{args.value}' is not a real YYYY-MM-DD date")
            return 2
        rendered = stored = value
    else:   # assignee
        rendered = stored = args.value.strip()

    backend.write_spec(info, set_frontmatter_key(info["text"], key, rendered))
    out.emit(args.json, {"ok": True, "id": info["id"], key: stored, "previous": current},
             f"{info['id']} — {key}: {stored}"
             + (f"  (was {current})" if current and current != stored else ""))
    return 0


def _supersede_refusal(args, current, reason: str) -> dict | None:
    """Why `record branch --supersede <reason>` may not move `work`, or `None` when it may.

    The one audited exception to `branch:`'s write-once: a rebuilt branch (the human's decision,
    or an epic's policy) records its new head with the previous one and the why beside it. Every
    other record, and a plain `--set` over a present `branch`, keep refusing."""
    if args.name != "branch":
        return {"code": "sp-record-supersede-not-branch",
                "message": f"--supersede moves only `branch.work`; `{args.name}:` has no "
                           f"supersede route"}
    if not reason.strip():
        return {"code": "sp-record-supersede-reason",
                "message": "--supersede needs the reason the branch was rebuilt"}
    bad = scalar_break(reason)
    if bad:
        return {"code": "sp-bad-scalar", "field": "reason",
                "message": f"`branch.reason` carries no line break or control character — "
                           f"got {bad}"}
    if not isinstance(current, dict) or not str(current.get("work") or "").strip():
        return {"code": "sp-record-supersede-nothing",
                "message": "`branch:` is not recorded yet — stamp it with a plain --set; "
                           "there is nothing to supersede"}
    new = [p.partition("=")[2].strip() for p in (args.set or [])
           if p.partition("=")[0].strip() == "work"]
    old = str(current["work"]).strip()
    if not new or not new[-1] or new[-1] == old:
        return {"code": "sp-record-supersede-same", "current": old,
                "message": f"--supersede needs --set work=<the rebuilt branch>, different from "
                           f"{old}"}
    return None


def _restates(current, pairs: list[str]) -> bool:
    """Whether every `field=value` pair is what the record already holds: a resumed run stamping
    the same fact again, which is done already, not a disagreement."""
    return isinstance(current, dict) and all(
        sep and str(current.get(k.strip())) == v.strip()
        for k, sep, v in (pair.partition("=") for pair in pairs))


def _unapprovable(args, info: dict, expect: str, root: str) -> dict | None:
    """Why `approved` cannot be stamped by who read `expect` (an `approval_version`, as JSON): the
    title or a section says something else now, or the ready gate is not met."""
    try:
        read = json.loads(expect)
    except ValueError:
        read = None
    if args.name != "approved" or not args.set or not is_approval_version(read):
        return {"code": "sp-bad-expect", "record": args.name,
                "message": "--expect goes with `approved --set` and is the version a read answered"}
    now = approval_version(info["id"], info["frontmatter"].get("title"), filled_bodies(info["sections"]), root)
    if changed := approval_changes(read, now):
        return {"code": "sp-approve-changed", "changed": changed,
                "message": f"changed after it was read ({', '.join(changed)}); nothing was approved"}
    ready = ready_report(info)
    if info["phase"] == "plans" and not ready["ok"]:
        return {"code": "sp-approve-not-ready", "missing": ready["missing"],
                "message": "the ready gate is not met; fill the missing sections first"}
    return None


def cmd_record(args, root: str, out: Emitter) -> int:
    """Read or merge ONE frontmatter record, through the backend.

    The seven records were the last thing the command surface wrote by editing the file at
    its path — `triage` stamping `priority`, `isolate` stamping `branch`, `conclude`
    stamping `merge`. That is a path write, so it worked only while the backend happened to
    be `files`; against GitHub there is no file to edit.

    Which records exist, which fields each declares and which are write-once all come from
    the schema, so adding a record stays a schema edit. A record declaring no `fields:` is
    not writable here at all — that is `outcome`, whose one writer is `promote --outcome`,
    and it falls out of the declaration rather than being named in the code."""
    schema = load_schema()
    declared = schema.get("frontmatter", {}).get("records", {})
    if args.name not in record_keys(schema):
        out.emit(args.json,
                 {"ok": False, "code": "sp-unknown-record", "record": args.name,
                  "declared": record_keys(schema),
                  "message": f"'{args.name}' is not a declared record — the declared ones are "
                         f"{', '.join(record_keys(schema))}"},
                 f"error: '{args.name}' is not a declared record")
        return 2
    rspec = declared.get(args.name, {})
    fields = list(rspec.get("fields", []))

    verb = rspec.get("verb")
    if verb and (args.set or getattr(args, "supersede", None) is not None):
        message = f"`{args.name}:` is written only by `cq specs {verb}`"
        out.emit(args.json, {"ok": False, "code": "sp-record-not-writable", "record": args.name,
                             "writtenBy": verb, "message": message}, f"refused: {message}")
        return 2

    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    info, err = read_one(backend, args.spec, out)
    if err:
        return out.emit_err(args.json, err)
    # Judged on the `info` written below, so the store's compare-and-swap covers whatever
    # changes after it.
    expect = getattr(args, "expect", None)
    if expect is not None and (refusal := _unapprovable(args, info, expect, root)):
        out.emit(args.json, {"ok": False, **refusal}, f"refused: {refusal['message']}")
        return 2
    if args.name == "approved" and fields and is_declared_epic(info):
        message = (f"spec {info['id']} is a declared epic — it has no design approval; approve "
                   "its members")
        out.emit(args.json, {"ok": False, "code": "sp-epic-level-no-approval", "id": info["id"],
                             "record": args.name, "message": message}, f"refused: {message}")
        return 2
    unreadable = unreadable_reason(info, args.name) if fields else None
    if unreadable:
        out.emit(args.json, {"ok": False, "code": "sp-record-unreadable", "id": info["id"],
                             "record": args.name, "message": unreadable},
                 f"refused: {unreadable}")
        return 2
    current = info["frontmatter"].get(args.name) or None

    supersede = getattr(args, "supersede", None)
    if supersede is not None:
        refusal = _supersede_refusal(args, current, supersede)
        if refusal:
            out.emit(args.json, {"ok": False, "record": args.name, **refusal},
                     f"refused: {refusal['message']}")
            return 2

    if not args.set:
        if args.json:
            print(json.dumps({"ok": current is not None, "id": info["id"],
                              "record": args.name, "value": current},
                             indent=2, ensure_ascii=False))
        else:
            print(f"{args.name}: {current}" if current is not None
                  else f"({args.name}: is unset)")
        return 0 if current is not None else 1

    if not fields:
        out.emit(args.json,
                 {"ok": False, "code": "sp-record-not-writable", "record": args.name,
                  "writtenBy": rspec.get("writtenBy", ""),
                  "message": f"`{args.name}:` declares no fields — its one writer is "
                         f"{rspec.get('writtenBy', 'another command')}"},
                 f"refused: `{args.name}:` is not written through this command")
        return 2
    if rspec.get("writeOnce") and current and supersede is None:
        if _restates(current, args.set):
            out.emit(args.json, {"ok": True, "id": info["id"], "record": args.name, "value": current},
                     f"{info['id']} — {args.name}: {current}  (unchanged)")
            return 0
        out.emit(args.json,
                 {"ok": False, "code": "sp-record-write-once", "record": args.name,
                  "current": current,
                  "message": f"`{args.name}:` is write-once and already reads {current} — a "
                         f"record that disagrees with reality is a finding to report, "
                         f"never a value to overwrite"},
                 f"refused: `{args.name}:` is already set to {current}")
        return 2

    merged = dict(current) if isinstance(current, dict) else {}
    for pair in args.set:
        k, sep, v = pair.partition("=")
        k, v = k.strip(), v.strip()
        if not sep or k not in fields:
            out.emit(args.json,
                     {"ok": False, "code": "sp-unknown-record-field", "record": args.name,
                      "given": pair, "fields": fields,
                      "message": f"expected `field=value` with field one of "
                             f"{', '.join(fields)} — got '{pair}'"},
                     f"error: expected `field=value` for `{args.name}:` — got '{pair}'")
            return 2
        if args.name == "branch" and k in ("supersedes", "reason"):
            message = f"`branch.{k}` is written only by --supersede <reason>"
            out.emit(args.json, {"ok": False, "code": "sp-record-supersede-only",
                                 "record": args.name, "field": k, "message": message},
                     f"refused: {message}")
            return 2
        bad = scalar_break(v)
        if bad:
            message = f"`{args.name}.{k}` carries no line break or control character — got {bad}"
            out.emit(args.json,
                     {"ok": False, "code": "sp-bad-scalar", "record": args.name, "field": k,
                      "char": bad, "message": message},
                     f"refused: {message}")
            return 2
        err = record_field_value_error(rspec, k, v)
        if err:
            out.emit(args.json,
                     {"ok": False, "code": "sp-invalid-record-value", "record": args.name,
                      "field": k, "given": v, "levels": rspec[k].get("levels", []),
                      "message": err},
                     f"refused: {err}")
            return 2
        merged[k] = v
        if args.name == "branch" and k == "work":
            refusal = _release_work_refusal(root, v)
            if refusal:
                out.emit(args.json, {"ok": False, "record": args.name, **refusal},
                         f"refused: {refusal['message']}")
                return 2
    if (args.name == "merge" and merged.get("pr")
            and merged.get("strategy") in MERGE_NO_PR_STRATEGIES):
        out.emit(args.json,
                 {"ok": False, "code": "sp-merge-pr-no-route", "record": args.name,
                  "strategy": merged.get("strategy"), "noPr": list(MERGE_NO_PR_STRATEGIES),
                  "message": f"`pr:` has no `gh pr merge` equivalent under "
                         f"`{merged.get('strategy')}` — the PR route is never offered "
                         f"under it, so there is nothing for `pr:` to record"},
                 f"refused: `pr:` is set but `{merged.get('strategy')}` has no PR route")
        return 2
    if args.name == "run":
        verdict = [pair.partition("=")[2].strip() for pair in args.set
                   if pair.partition("=")[0].strip() == "verifier"]
        attested = any(pair.replace(" ", "") == "by=verifier" for pair in args.set)
        if verdict and verdict[-1] in RUN_VERDICTS and not attested:
            out.emit(args.json,
                     {"ok": False, "code": "sp-run-verdict-unattested", "record": args.name,
                      "given": verdict[-1],
                      "message": f"`verifier={verdict[-1]}` is the verdict of the `verifier` agent: "
                             f"state it with `--set by=verifier` in the same call, or write "
                             f"`verifier=not-run`"},
                     "refused: a verifier verdict needs `--set by=verifier`")
            return 2
        if verdict and verdict[-1] not in RUN_VERDICTS:
            merged.pop("by", None)
    if args.name == "integrationDecision":
        if merged.get("decision") != "defer":
            merged.pop("until", None)
        elif parse_field_date(str(merged.get("until") or "")) is None:
            message = ("`decision=defer` needs `until=<YYYY-MM-DD>`, the day the alert comes "
                       "back after")
            out.emit(args.json,
                     {"ok": False, "code": "sp-integration-decision-until", "record": args.name,
                      "given": merged.get("until"), "message": message},
                     f"refused: {message}")
            return 2
    if supersede is not None:
        merged["supersedes"] = str(current.get("work", "")).strip()
        merged["reason"] = supersede.strip()
    if args.name == "approved":
        from quenching.mcp.server import in_tool_call
        from quenching.specs.roles import env_agent
        # The MCP asks the client before `human`; an agent's shell has nothing that asks.
        if merged.get("by", "human") == "human" and env_agent() and not in_tool_call():
            message = (f"an agent does not approve as a person: they run `{CQ} specs record "
                       f"{info['id']} approved --set=by=human` in their own terminal or use their "
                       "portal; use `by=human-in-context` only if they already said yes in this "
                       "conversation")
            out.emit(args.json,
                     {"ok": False, "code": "sp-approved-agent-human", "id": info["id"],
                      "record": args.name, "message": message}, f"refused: {message}")
            return 2
        merged.setdefault("date", datetime.date.today().isoformat())
    # The schema's field order, so a record reads the same however it was assembled and a
    # re-stamp never reshuffles what a human wrote.
    ordered = {k: merged[k] for k in fields if k in merged}
    text = set_frontmatter_record(info["text"], args.name, ordered)
    if supersede is not None:
        # A rebuilt branch carries a new diff: the old head's review signature does not cover it,
        # so the conclude reads the diff again and re-stamps `reviewed`.
        text = drop_frontmatter_record(text, "reviewed")
    backend.write_spec(info, text)
    out.emit(args.json,
             {"ok": True, "id": info["id"], "record": args.name, "value": ordered},
             f"{info['id']} — {args.name}: "
             f"{{{', '.join(f'{k}: {v}' for k, v in ordered.items())}}}")
    return 0

"""`cq specs mcp` — the specs service's MCP surface (reads, writes, gated moves), over stdio.

A second port of the SAME core `cq specs` runs on. Every tool builds the argv of the CLI verb it
mirrors and dispatches it in-process through `quenching.specs.commands.cli.main`, so the backend,
the CAS, the refusals and the exit codes are the CLI's; this module owns the specs tool tables,
their argument validation, the paging and the specs resources, and nothing about the store. The
protocol, the transport and the size ceiling are the common core's (`quenching.mcp.server`), the
same one `cq mcp` mounts with these tables inside its wider catalog.

* Closed by construction: the tool tables are closed maps from a tool name to a fixed verb. No
  tool takes an argv, so no argument can reach a verb the table does not name.
* One human decision, asked once. `approved` is the only gated write: the server asks the human
  through the client (`elicitation/create`) and runs the verb only on an accept, writing
  `by=human` and only on a spec that met the ready gate. There is no argument that confirms: a
  client without the `elicitation` capability gets a refusal, never a silent pass. A stamp that
  claims no human (`by` session or orchestrator-forced, the values the CLI writes for the simple
  track and declared autonomy) is not that decision and writes without asking, still only on a
  spec that met the ready gate. `by` human-in-context is a human's word the session already
  read in the conversation (the go on develop's sheet, the yes of execute's inline question):
  it writes without asking too, so the human is never asked the same go twice, and the value
  says the word was read rather than confirmed by the client. Everything the
  flow concludes after that approval — the `reviewed`, `merge` and `outcome` records and
  `promote` — writes without asking, because the approval already covers the run and the verbs
  behind them are mechanical.
* Size is a contract: no tool returns a whole spec. Reads go by section and by task, listings are
  paged, and a final guard cuts any answer above `MAX_CHARS` with `truncated: true`.
* Resources (read-only context): the specs configuration (`quenching://config`, the payload of
  `cq specs config`), the standards under `docs/standards/` and the OKF glossary. A document is
  read whole only when it fits `DOC_WHOLE`; otherwise by outline and `?section=`; the glossary by
  `?term=`. A URI resolves only to the two fixed files or to a `.md` inside `docs/standards/`.
"""
from __future__ import annotations

import importlib
import json
import os
import re
import sys
from datetime import date
from urllib.parse import parse_qs, urlsplit

from quenching.common.version import VERSION
from quenching.mcp import server, shorten
from quenching.mcp.server import (BAD_PARAMS, MAX_CHARS, NOT_FOUND,  # noqa: F401 — re-exported
                                  PROTOCOL_VERSIONS, ResourceError, Session, ToolArgs)
from quenching.specs.contract import CONTRACTS
from quenching.specs.directory import ROLES
from quenching.specs.parse import PHASES

DEFAULT_LIMIT, MAX_LIMIT = 50, 200
MOMENTS = ("decision", "build", "close")
ORDERS = ("rank", "priority")
SCOPES = ("global", "current")

DOC_WHOLE = 24_000
RESOURCE_SCHEME = "quenching"
RESOURCE_PATH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
GLOSSARY_ENTRY = re.compile(
    r"^\s*[*-]\s+(?:\[(?P<linked>[^\]]+)\]\([^)]*\)|\*\*(?P<plain>[^*]+)\*\*)")
MAX_TERMS = 20

ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
FIELD = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
MAX_BODY = 200_000
MAX_SECTIONS = 13
GATED_RECORDS = ("approved",)
FREE_RECORDS = ("priority", "refined", "branch", "pr", "reviewed", "merge", "buildCost", "run", "swept", "released",
                "costOfDelay", "testCost", "integrationDecision", "agentTime")
TASK_ACTIONS = ("check", "uncheck", "block", "descope", "add-files")
# Who decided an `approved` stamp: `human` is asked through the client; `human-in-context` is
# a human's go the session already read in the conversation; `session` and
# `orchestrator-forced` claim no human. The last three write without asking, as the CLI does.
# `low-gear` is historical and never written.
APPROVED_BY = ("human", "human-in-context", "session", "orchestrator-forced")


def _text(args: dict, key: str, required: bool = False) -> str | None:
    value = args.get(key)
    if value is None:
        if required:
            raise ToolArgs(f"`{key}` is required")
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ToolArgs(f"`{key}` must be a string")
    value = str(value).strip()
    if not value or value.startswith("-") or "\n" in value:
        raise ToolArgs(f"`{key}` is not a valid value")
    return value


def _id(args: dict, key: str, required: bool = False) -> str | None:
    value = _text(args, key, required)
    if value is not None and not ID.match(value):
        raise ToolArgs(f"`{key}` must be a spec id")
    return value


def _choice(args: dict, key: str, allowed: tuple) -> str | None:
    value = _text(args, key)
    if value is not None and value not in allowed:
        raise ToolArgs(f"`{key}` must be one of {', '.join(allowed)}")
    return value


def _int(args: dict, key: str, default: int, low: int, high: int) -> int:
    value = args.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ToolArgs(f"`{key}` must be an integer from {low} to {high}")
    return value


def _flag(args: dict, key: str) -> bool:
    value = args.get(key)
    if value is not None and not isinstance(value, bool):
        raise ToolArgs(f"`{key}` must be true or false")
    return bool(value)


def _page(args: dict) -> tuple[int, int]:
    return _int(args, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT), _int(args, "offset", 0, 0, 10**9)


def _paged(payload: dict, key: str, args: dict) -> dict:
    limit, offset = _page(args)
    rows = payload.get(key)
    if not isinstance(rows, list):
        return payload
    window = rows[offset:offset + limit]
    end = offset + len(window)
    payload[key] = window
    payload.update({"returned": len(window), "offset": offset,
                    "nextOffset": end if end < len(rows) else None})
    return payload


def _contract(args: dict) -> list[str]:
    name = _choice(args, "contract", CONTRACTS)
    return ["--contract", name] if name else []


def _scope(args: dict) -> list[str]:
    """The scope filters of `specs_list` and `specs_next` (spec 752), as CLI flags."""
    argv = []
    for key in SCOPE:
        value = _text(args, key)
        if value:
            argv += [f"--{key}", value]
    return argv


def _list(args: dict) -> list[str]:
    _page(args)   # refused before the read, not on the slice of its answer
    argv = ["list", "--lean"]
    phase = _choice(args, "phase", (*PHASES, "all"))
    plan = [arg for key in PLAN for arg in (f"--{key}", _text(args, key)) if _text(args, key)]
    unplaced = ["--unplaced"] if _flag(args, "unplaced") else []
    return (argv + (["--phase", phase] if phase else []) + _scope(args) + plan + unplaced
            + _contract(args))


MAX_BRIEF = 20
DOTTED_FIELD = re.compile(r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)*")


def _status(args: dict) -> list[str]:
    fields = args.get("fields")
    if isinstance(fields, str):   # comma-separated, as the CLI's `--fields`
        fields = [path.strip() for path in fields.split(",")]
    if fields is None:
        picked = []
    elif isinstance(fields, list) and fields and all(
            isinstance(f, str) and DOTTED_FIELD.fullmatch(f) for f in fields):
        picked = ["--fields", ",".join(fields)]
    else:
        raise ToolArgs("`fields` must be a list of dotted paths of the payload, such as "
                       "`tasks.checked`")
    specs = args.get("specs")
    if specs is None:
        return ["status", "--spec", _id(args, "spec", True)] + picked + _contract(args)
    if args.get("spec") is not None or args.get("contract") is not None:
        raise ToolArgs("give `specs` alone, or `spec` (with `contract`) — not both")
    if not isinstance(specs, list) or not 1 <= len(specs) <= MAX_BRIEF:
        raise ToolArgs(f"`specs` must be a list of 1 to {MAX_BRIEF} spec ids")
    return ["status", "--specs", ",".join(_id({"specs": s}, "specs", True) for s in specs)] + picked


def _show(args: dict) -> list[str]:
    argv = ["show", _id(args, "spec", True)]
    tasks = args.get("tasks")
    tasks = [] if tasks is None else tasks
    if not isinstance(tasks, list) or len(tasks) > 20:
        raise ToolArgs("`tasks` must be a list of at most 20 task ids")
    for task in tasks:
        argv += ["--task", _text({"task": task}, "task", True)]
    full = args.get("full", False)
    if not isinstance(full, bool):
        raise ToolArgs("`full` must be true or false")
    if full and tasks:
        raise ToolArgs("`full` asks for the whole document and `tasks` for a slice — give one")
    return argv + (["--full"] if full else [])


def _headings(args: dict) -> str | None:
    """`headings` as the CLI's one comma-separated argument, given a string or a list of headings."""
    key = "headings"
    if args.get("heading") is not None:
        if args.get("headings") is not None:
            raise ToolArgs("give `headings` or `heading`, not both")
        key = "heading"
    value = args.get(key)
    if isinstance(value, str) and value.lstrip().startswith("["):
        # a client often sends the list serialized as a string: read it as the list
        try:
            decoded = json.loads(value)
        except ValueError:
            decoded = None
        if isinstance(decoded, list):
            value = decoded
    if not isinstance(value, list):
        return _text(args, key)
    if len(value) > MAX_SECTIONS:
        raise ToolArgs(f"`{key}` takes at most {MAX_SECTIONS} headings")
    items = [_text({key: item}, key, True) for item in value]
    if any("," in item for item in items):
        raise ToolArgs(f"a heading in the `{key}` list cannot carry a comma")
    return ",".join(items) or None


def _section(args: dict) -> list[str]:
    argv = ["section", _id(args, "spec", True)]
    headings, moment = _headings(args), _choice(args, "moment", MOMENTS)
    if bool(headings) == bool(moment):
        raise ToolArgs("give exactly one of `headings` or `moment`")
    if headings:
        argv.append(headings)
    else:
        argv += ["--moment", moment]
    scope = _choice(args, "scope", SCOPES)
    return argv + (["--scope", scope] if scope else [])


def _next(args: dict) -> list[str]:
    epic, spec = _id(args, "epic"), _id(args, "spec")
    milestone = _text(args, "milestone", False)
    if sum(x is not None and x != "" for x in (epic, spec, milestone)) > 1:
        raise ToolArgs("give one of `epic`, `spec` or `milestone`")
    scope, autonomous = _scope(args), _flag(args, "autonomous")
    order = _choice(args, "order", ORDERS)
    front = (["--order", order] if order else []) + (
        ["--include-claimed"] if _flag(args, "include_claimed") else [])
    limit, offset = _page(args)
    if scope and (epic or spec or milestone):
        raise ToolArgs("`team`, `area`, `owner` and `assignee` narrow the front only")
    if front and (epic or spec or milestone):
        raise ToolArgs("`order` and `include_claimed` belong to the front only")
    if epic or milestone:
        asked = ["--epic", epic] if epic else ["--milestone", milestone]
        return ["next", *asked, "--limit", str(limit), "--offset", str(offset),
                *(["--autonomous"] if autonomous else [])]
    if spec:
        return ["next", "--spec", spec]
    return ["next", "--front", *scope, *front]


def _epic(args: dict) -> list[str]:
    effort = ["--effort"] if _flag(args, "effort") else []
    return ["status", "--epic", _id(args, "epic", True), *effort] + _contract(args)


def _schema(props: dict, required: list[str] | None = None) -> dict:
    """Every specs tool also takes `root`: the CLI's `--root`, for one call."""
    return {"type": "object", "properties": {**props, "root": server.ROOT},
            "required": required or [], "additionalProperties": False}


SPEC = {"type": ["string", "integer"], "description": "the spec id"}
CONTRACT = {"contract": {"type": "string", "enum": list(CONTRACTS),
                         "description": "add the contract's envelope (`schema`, `version`, `kind`) "
                                        "to the same payload"}}
SCOPE = {"team": {"type": "string", "description": "only the specs of this team id"},
         "area": {"type": "string", "description": "only the specs of this area id"},
         "owner": {"type": "string", "description": "only the specs this person owns (id, handle "
                                                    "or @me)"},
         "assignee": {"type": "string", "description": "only the specs assigned to this person "
                                                       "(id, handle or @me)"}}
PLAN = {"milestone": {"type": "string", "description": "only this milestone's scope"},
        "project": {"type": "string", "description": "only this project's scope"},
        "type": {"type": "string", "description": "only this type"}}
PAGE = {"limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT,
                  "description": f"page size (default {DEFAULT_LIMIT})"},
        "offset": {"type": "integer", "minimum": 0, "description": "rows to skip"}}
OVERRIDE = {"as_role": {"type": "string", "enum": list(ROLES),
                        "description": "act in this role though the actor's does not cover the "
                                       "write (the role policy); needs `reason`, kept in the "
                                       "activity feed"},
            "reason": {"type": "string", "description": "with `as_role`: why, one line"}}
SECTIONS = {"type": "array", "minItems": 1, "maxItems": MAX_SECTIONS,
            "description": "several sections in one atomic write, in canonical headings",
            "items": {"type": "object", "properties": {"heading": {"type": "string"},
                                                       "body": {"type": "string"}},
                      "required": ["heading", "body"], "additionalProperties": False}}
MEMBERS = {"type": "array", "minItems": 1, "maxItems": 50,
           "description": "several members in one atomic write, in order",
           "items": {"type": "object",
                     "properties": {"spec": SPEC, "group": {"type": "string"},
                                    "label": {"type": "string"},
                                    "after": {"type": ["string", "array"],
                                              "items": {"type": "string"},
                                              "description": "labels or member spec ids"}},
                     "required": ["spec"], "additionalProperties": False}}

# name -> (description, input schema, argv builder, paged payload key or None)
TOOLS: dict[str, tuple] = {
    "specs_list": (
        "List the specs (id, title, phase, state, path), paged. Lean: no stage or task counts. "
        "`team`, `area`, `owner`, `assignee` narrow it to a scope, `milestone` to a "
        "plan, and add both to each row; `type` to one `workItemType`; `unplaced` to the open "
        "specs with no milestone, project or due.",
        _schema({"phase": {"type": "string", "enum": [*PHASES, "all"]}, **PAGE, **SCOPE, **PLAN,
                 "unplaced": {"type": "boolean"}, **CONTRACT}),
        _list,
        "specs"),
    "specs_status": (
        "One spec's derived stage, section states, task progress, records and ready gate. "
        "Carries no section body. `specs` (a list, at most 20) instead returns one brief row "
        "per spec from one read: stage, stamped record names, ready, task counts. `fields` "
        "(dotted paths, e.g. `tasks.checked`) returns `id` and only those.",
        _schema({"spec": SPEC, "specs": {"type": "array", "items": SPEC, "minItems": 1,
                                         "maxItems": 20},
                 "fields": {"type": "array", "items": {"type": "string"}},
                 **CONTRACT}), _status, None),
    "specs_show": (
        "One spec's map, or only the named tasks (`tasks`: ids) with their files, pattern and "
        "verify, or the whole document with `full` (never together with `tasks`; above the "
        "ceiling it is cut and flagged `truncated`).",
        _schema({"spec": SPEC, "tasks": {"type": "array", "items": {"type": "string"},
                                          "maxItems": 20},
                 "full": {"type": "boolean"}}, ["spec"]), _show, None),
    "specs_section": (
        "Read spec sections: `headings` (a list of canonical headings, or one comma-separated "
        "string) or `moment` (decision, build, close); `scope` narrows ## Handoff. An answer "
        "above the ceiling is cut and flagged `truncated`.",
        _schema({"spec": SPEC, "headings": {"type": ["string", "array"],
                                            "items": {"type": "string"},
                                            "maxItems": MAX_SECTIONS},
                 "heading": {"type": ["string", "array"], "items": {"type": "string"},
                             "maxItems": MAX_SECTIONS, "description": "same as `headings`"},
                 "moment": {"type": "string", "enum": list(MOMENTS)},
                 "scope": {"type": "string", "enum": list(SCOPES)}}, ["spec"]), _section, None),
    "specs_next": (
        "The next action of one spec (`spec`, composition-aware: a ready task, else the ready "
        "members), the specs of a composite (`epic`) or of a `milestone` ready to run now and "
        "those left out with why, or the ranked "
        "front of every active spec (none), paged; `team`, `area`, `owner`, `assignee` "
        "narrow the front to a scope.",
        _schema({"spec": SPEC, "epic": SPEC, "milestone": {"type": "string"}, **PAGE, **SCOPE,
                 "autonomous": {"type": "boolean", "description":
                                "with `epic`/`milestone`: also the specs below approved"},
                 "order": {"type": "string", "enum": list(ORDERS),
                           "description": "the front's ordering (default rank)"},
                 "include_claimed": {"type": "boolean", "description":
                                     "the front also lists specs another machine holds"}}),
        _next, None),
    "specs_epic_progress": (
        "One spec's composition: progress per wave, its blocked members and critical path.",
        _schema({"epic": SPEC, **CONTRACT,
                 "effort": {"type": "boolean", "description":
                            "also the effort totals (reads the whole store)"}}, ["epic"]),
        _epic, None),
}


def _rec_fields(args: dict) -> list[str]:
    fields = args.get("fields")
    if not isinstance(fields, dict) or not fields or len(fields) > 20:
        raise ToolArgs("`fields` must be an object of 1 to 20 entries")
    argv = []
    for key, value in fields.items():
        if not FIELD.fullmatch(str(key)):
            raise ToolArgs(f"`{key}` is not a field name")
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ToolArgs(f"field `{key}` must be a string or a number")
        value = str(value).strip()
        if "\n" in value:  # an empty scalar is absence, and the shell accepts `--set key=`
            raise ToolArgs(f"field `{key}` is not a valid value")
        argv += ["--set", f"{key}={value}"]
    return argv


def _sections(args: dict) -> list[tuple[str, str]] | None:
    """`sections` as `(heading, body)` pairs, or None when the call does not carry it."""
    sections = args.get("sections")
    if sections is None:
        return None
    if not isinstance(sections, list) or not 1 <= len(sections) <= MAX_SECTIONS:
        raise ToolArgs(f"`sections` must be a list of 1 to {MAX_SECTIONS} objects")
    out = []
    for item in sections:
        if not isinstance(item, dict) or set(item) != {"heading", "body"}:
            raise ToolArgs("each of `sections` is an object with exactly `heading` and `body`")
        heading = _text(item, "heading", True)
        if "," in heading:
            raise ToolArgs("a `sections` heading names one heading")
        body = item["body"]
        if not isinstance(body, str) or not body.strip():
            raise ToolArgs(f"`{heading}` needs a non-empty `body`")
        out.append((heading, body))
    return out


def _stream(pairs: list[tuple[str, str]]) -> str:
    """The CLI's multi-section stdin: one `## <Heading>` line opening each body."""
    text = "\n".join(f"## {heading}\n\n{body.strip(chr(10))}\n" for heading, body in pairs)
    if len(text) > MAX_BODY:
        raise ToolArgs(f"the sections are above {MAX_BODY} characters; write them in parts")
    return text


def _override(args: dict) -> list[str]:
    """`as_role` and `reason`, the role policy's override (spec 756), as CLI flags; the core
    refuses a half or a bad pair with `sp-role-bad-override`."""
    argv = []
    for key, flag in (("as_role", "--as-role"), ("reason", "--reason")):
        value = _text(args, key)
        if value:
            argv += [flag, value]
    return argv


def _w_new(args: dict) -> list[str]:
    argv = ["new", _text(args, "name", True), *_override(args)]
    for key, flag in (("title", "--title"), ("subject", "--subject"), ("type", "--type"),
                      ("tags", "--tags"), ("complexity", "--complexity"), ("team", "--team"),
                      ("level", "--level"),
                      ("area", "--area")):
        value = _text(args, key)
        if value:
            argv += [flag, value]
    policy = _choice(args, "verification", ("per-task", "per-section", "end-of-plan"))
    return argv + (["--verification", policy] if policy else [])


def _w_new_stdin(args: dict) -> str | None:
    pairs = _sections(args)
    return _stream(pairs) if pairs else None


def _w_section(args: dict) -> list[str]:
    pairs = _sections(args)
    if pairs is not None:
        if any(args.get(key) is not None for key in ("heading", "body", "scope")):
            raise ToolArgs("give `sections`, or `heading` and `body` — not both")
        return ["section", _id(args, "spec", True), ",".join(h for h, _ in pairs), "--write"]
    heading = _text(args, "heading", True)
    if "," in heading:
        raise ToolArgs("one `heading` per call; several go in `sections`")
    argv = ["section", _id(args, "spec", True), heading, "--write"]
    scope = _choice(args, "scope", SCOPES)
    return argv + (["--scope", scope] if scope else [])


def _w_section_stdin(args: dict) -> str:
    pairs = _sections(args)
    if pairs is not None:
        return _stream(pairs)
    body = args.get("body")
    if not isinstance(body, str) or not body.strip():
        raise ToolArgs("`body` is required")
    if len(body) > MAX_BODY:
        raise ToolArgs(f"`body` is above {MAX_BODY} characters; write the section in parts")
    return body if body.endswith("\n") else body + "\n"


def _record_name(args: dict) -> str:
    name = _text(args, "name", True)
    if name not in FREE_RECORDS + GATED_RECORDS:
        raise ToolArgs(f"`name` must be one of {', '.join(FREE_RECORDS + GATED_RECORDS)}")
    return name


def _approved_by(args: dict) -> str:
    """`by` of an `approved` stamp, beside `name` or in `fields`: `human` unless the call names who
    else decided. `fields` carries nothing else but today's `date`, which the server writes."""
    by, fields = _choice(args, "by", APPROVED_BY), args.get("fields")
    if fields is None:
        return by or "human"
    if (not isinstance(fields, dict) or not fields or set(fields) - {"by", "date"}
            or not all(isinstance(value, str) for value in fields.values())):
        raise ToolArgs("`approved` takes in `fields` only `by` and today's `date`: pass `by` "
                       f"beside `name` ({', '.join(APPROVED_BY)}; default human, asked through "
                       "the client)")
    if "date" in fields and fields["date"].strip() != date.today().isoformat():
        raise ToolArgs("`approved` is dated today by the server: leave `date` out")
    inside = _choice(fields, "by", APPROVED_BY)
    if by and inside and by != inside:
        raise ToolArgs("`by` and `fields.by` differ: give `by`")
    return by or inside or "human"


def _by_as_field(args: dict) -> dict:
    """A free record's `by`, sent beside `name`, read as `fields.by`."""
    by, fields = _text(args, "by"), args.get("fields")
    if not by or not (fields is None or isinstance(fields, dict)):
        return args
    fields = fields or {}
    if "by" in fields and str(fields["by"]).strip() != by:
        raise ToolArgs("`by` and `fields.by` differ: give one")
    return {**args, "fields": {**fields, "by": by}}


def _w_record(args: dict) -> list[str]:
    name = _record_name(args)
    if name == "approved":
        by = _approved_by(args)
        return ["record", _id(args, "spec", True), name,
                "--set", f"date={date.today().isoformat()}", "--set", f"by={by}",
                *_override(args)]
    argv = ["record", _id(args, "spec", True), name, *_rec_fields(_by_as_field(args)),
            *_override(args)]
    if args.get("supersede") is not None:
        if name != "branch":
            raise ToolArgs("`supersede` moves only `branch.work`")
        argv += ["--supersede", _text(args, "supersede", True)]
    return argv


def _w_task(args: dict) -> list[str]:
    action = _choice(args, "action", TASK_ACTIONS)
    if not action:
        raise ToolArgs("`action` is required")
    argv = ["task", "--spec", _id(args, "spec", True), f"--{action}", _text(args, "task", True)]
    reason = args.get("reason")
    if action in ("block", "descope", "add-files") and not reason:
        raise ToolArgs(f"`reason` is required to {action}")
    for key in ("reason", "subject", "commit", "replaced_by"):
        value = args.get(key)
        if value is not None:
            if not isinstance(value, str) or not value.strip() or "\n" in value:
                raise ToolArgs(f"`{key}` must be a one-line string")
            argv += [f"--{key.replace('_', '-')}", value.strip()]
    files = args.get("files")
    if files is not None:
        if not isinstance(files, list) or not all(isinstance(f, str) and f for f in files):
            raise ToolArgs("`files` must be a list of paths")
        argv += [f"--file={f}" for f in files]
    return argv


def _w_epic_add(args: dict) -> list[str]:
    argv = ["epic", "add", _id(args, "epic", True), _id(args, "spec", True)]
    for key in ("after", "group", "label"):
        value = _text(args, key)
        if value:
            argv += [f"--{key}", value]
    return argv + (["--move"] if _flag(args, "move") else [])


MAX_MEMBERS = 50


def _members(args: dict) -> list[dict] | None:
    """`members` as the CLI's `--batch` list, or None when the call does not carry it."""
    members = args.get("members")
    if members is None:
        return None
    if not isinstance(members, list) or not 1 <= len(members) <= MAX_MEMBERS:
        raise ToolArgs(f"`members` must be a list of 1 to {MAX_MEMBERS} objects")
    if any(args.get(key) is not None for key in ("spec", "after", "group", "label")):
        raise ToolArgs("give `members`, or `spec` with its `after`, `group`, `label` — not both")
    out = []
    for item in members:
        if not isinstance(item, dict) or "spec" not in item or set(item) - {"spec", "group",
                                                                           "after", "label"}:
            raise ToolArgs("each of `members` is an object with `spec` and optional `group`, "
                           "`after`, `label`")
        entry = {"spec": _id(item, "spec", True)}
        for key in ("group", "label"):
            value = _text(item, key)
            if value:
                entry[key] = value
        after = item.get("after")
        if after is not None:
            if isinstance(after, str) and after.lstrip().startswith("["):
                try:   # the list sent serialized: never split into bracketed labels
                    after = json.loads(after)
                except ValueError:
                    raise ToolArgs("a member's `after` is not a valid JSON list") from None
            elif isinstance(after, str):
                after = [a for a in after.split(",") if a.strip()]
            if not isinstance(after, list):
                raise ToolArgs("a member's `after` is a list of labels or member spec ids")
            entry["after"] = [_text({"after": a}, "after", True) for a in after]
        out.append(entry)
    return out


def _w_link_add_stdin(args: dict) -> str | None:
    members = _members(args)
    return json.dumps(members) if members is not None else None


def _w_link_add(args: dict) -> list[str]:
    if _members(args) is not None:
        return ["link", "add", _id(args, "epic", True), "--batch"]
    argv = ["link", "add", _id(args, "epic", True), _id(args, "spec", True)]
    for key in ("after", "group", "label"):
        value = _text(args, key)
        if value:
            argv += [f"--{key}", value]
    return argv


def _w_link_remove(args: dict) -> list[str]:
    return ["link", "remove", _id(args, "epic", True), _id(args, "spec", True)]


def _w_discover(args: dict) -> list[str]:
    text = args.get("text")
    if not isinstance(text, str) or not text.strip() or "\n" in text or len(text) > 2000:
        raise ToolArgs("`text` must be a one-line string of at most 2000 characters")
    return ["discover", _id(args, "spec", True), text.strip()]


def _w_push(args: dict) -> list[str]:
    return ["push"]


def _w_promote(args: dict) -> list[str]:
    argv = ["promote", _id(args, "spec", True)]
    to, outcome = _choice(args, "to", ("plans", "archive")), _choice(args, "outcome",
                                                                       ("done", "abandoned"))
    dry = args.get("dry_run", False)
    if not isinstance(dry, bool):
        raise ToolArgs("`dry_run` must be true or false")
    return (argv + (["--to", to] if to else []) + (["--outcome", outcome] if outcome else [])
            + (["--dry-run"] if dry else []))


def _gate_record(args: dict) -> str | None:
    name = _record_name(args)
    if name not in GATED_RECORDS or _approved_by(args) != "human":
        return None
    return f"Stamp the `{name}` record on spec {_id(args, 'spec', True)}? This records a human decision."


def _preflight_record(args: dict, root: str) -> dict | None:
    """`approved` only on a spec that met the ready gate: refuse before asking the human."""
    if _record_name(args) != "approved":
        return None
    code, payload, stderr = run_core(["status", "--spec", _id(args, "spec", True)], root)
    if payload is None or code > 1:
        return payload or {"ok": False, "code": "mcp-core-failure", "message": stderr}
    ready = payload.get("ready") or {}
    # A declared epic has no ready gate: the core's own refusal says why it takes no approval.
    if payload.get("phase") == "plans" and ready.get("applies", True) and not ready.get("ok"):
        return {"ok": False, "code": "mcp-not-ready",
                "message": "the ready gate is not met; fill the missing sections first",
                "missing": ready.get("missing"), "malformed": ready.get("malformed")}
    return None


# name -> (description, schema, argv builder, stdin builder, gate text builder, preflight)
WRITES: dict[str, tuple] = {
    "specs_create": (
        "Capture a new spec into plans/ (`name`, optional `title`, `subject`, `type`, `tags`, "
        "`complexity`, `verification`, `level`, `team`, `area`); `sections` writes the first bodies in the same capture "
        "(`## Problem` among them), refused whole on a repeated or non-canonical heading.",
        _schema({"name": {"type": "string"}, "title": {"type": "string"},
                 "subject": {"type": "string"},
                 "type": {"type": "string"}, "tags": {"type": "string"},
                 "level": {"type": "string", "enum": ["epic"],
                           "description": "declare the new spec an epic"},
                 "team": {"type": "string", "description": "a team id of `specs.teams`"},
                 "area": {"type": "string", "description": "an area id of `specs.areas`"},
                 "complexity": {"type": "string", "enum": ["low", "medium", "high", "xhigh"]},
                 "verification": {"type": "string",
                                  "enum": ["per-task", "per-section", "end-of-plan"]},
                 "sections": SECTIONS, **OVERRIDE},
                ["name"]), _w_new, _w_new_stdin, None, None),
    "specs_section_write": (
        "Replace ONE section's body (`heading`, `body`; `scope` narrows ## Handoff to one block), "
        "or several in ONE atomic write (`sections`: `{heading, body}` objects), refused whole — "
        "nothing written — on a repeated or non-canonical heading. At most "
        f"{MAX_BODY} characters per call: write a long section in parts.",
        _schema({"spec": SPEC, "heading": {"type": "string"}, "body": {"type": "string"},
                 "scope": {"type": "string", "enum": list(SCOPES)}, "sections": SECTIONS},
                ["spec"]), _w_section, _w_section_stdin, None, None),
    "specs_record": (
        "Merge fields into ONE record. `approved` only stamps a spec that met "
        "the ready gate: with `by` human (the default) it asks the human first and writes date "
        "and by=human after the confirmation; `by` human-in-context (the human already said go "
        "in this conversation, never inferred) and `by` session or orchestrator-forced (no human) "
        f"write without asking. {', '.join(FREE_RECORDS)} write without asking. `outcome` "
        "is not here: `specs_promote` is its one writer. `supersede` (branch only, the reason) "
        "moves a recorded `work` to a rebuilt branch given in `fields`.",
        _schema({"spec": SPEC, "name": {"type": "string",
                                         "enum": list(FREE_RECORDS + GATED_RECORDS)},
                 "fields": {"type": "object"},
                 "by": {"type": "string",
                        "description": f"`approved`: {', '.join(APPROVED_BY)} (default human); "
                                       "else `fields.by`"},
                 "supersede": {"type": "string",
                               "description": "branch only: why the branch was rebuilt"},
                 **OVERRIDE},
                ["spec", "name"]),
        _w_record, None, _gate_record, _preflight_record),
    "specs_task": (
        "Check, uncheck, block or descope ONE task (`action`, `task`), or `add-files` (`files`) "
        "to an open one; block, descope and add-files need a `reason`; check takes optional `subject` and `commit`; descope takes optional `replaced_by`, the task that "
        "delivers the work instead.",
        _schema({"spec": SPEC, "action": {"type": "string", "enum": list(TASK_ACTIONS)},
                 "task": {"type": "string"}, "reason": {"type": "string"},
                 "subject": {"type": "string"}, "commit": {"type": "string"},
                 "replaced_by": {"type": "string"},
                 "files": {"type": "array", "items": {"type": "string"}}},
                ["spec", "action", "task"]), _w_task, None, None, None),
    "specs_epic_add": (
        "Historical alias of `specs_link_add`: list a spec as a member of another.",
        _schema({"epic": SPEC, "spec": SPEC, "after": {"type": "string"},
                 "group": {"type": "string"}, "label": {"type": "string"},
                 "move": {"type": "boolean"}}, ["epic", "spec"]), _w_epic_add, None, None, None),
    "specs_link_add": (
        "List a spec as a member of a composite (`epic`): the composite's `## Tasks` gains a spec "
        "item; the member may belong to several composites. `members` lists several in ONE "
        "atomic write, in order (`after` may name a label or a member spec of the list), "
        "refused whole on any error; the payload returns each label.",
        _schema({"epic": SPEC, "spec": SPEC, "after": {"type": "string"},
                 "group": {"type": "string"}, "label": {"type": "string"},
                 "members": MEMBERS},
                ["epic"]), _w_link_add, _w_link_add_stdin, None, None),
    "specs_link_remove": (
        "Take a spec out of a composite; refuses while another item waits `after` it.",
        _schema({"epic": SPEC, "spec": SPEC}, ["epic", "spec"]),
        _w_link_remove, None, None, None),
    "specs_discover": (
        "Append one finding line to the spec's ## Discoveries.",
        _schema({"spec": SPEC, "text": {"type": "string"}}, ["spec", "text"]),
        _w_discover, None, None, None),
    "specs_promote": (
        "Move a spec between plans/ and archive/ (`to`, `outcome`). The approval already given "
        "covers the close-out, so the verb runs without asking; it is never forced and refuses "
        "(exit 2) only while the `## Outcome` gate or an open task blocks a `done` archive. "
        "`dry_run` reports what the move would do, or which gate refuses it, and writes nothing.",
        _schema({"spec": SPEC, "to": {"type": "string", "enum": ["plans", "archive"]},
                 "outcome": {"type": "string", "enum": ["done", "abandoned"]},
                 "dry_run": {"type": "boolean"}}, ["spec"]),
        _w_promote, None, None, None),
    "specs_push": (
        "Publish every pending local write of this clone in one push of the store branch, the "
        "same as `cq specs push`. No confirmation gate: calling the tool is the publish.",
        _schema({}, []), _w_push, None, None, None),
}


# The write tools that leave the machine: published in the `external` class, `openWorldHint` set.
EXTERNAL = frozenset({"specs_push"})


# The `cq specs` verb path each hand-written tool serves: what the catalog coverage scan
# (`quenching.mcp.coverage`) counts as covered beside the catalog's own rows.
COVERS: dict[str, tuple[str, ...]] = {
    "specs_list": ("list",), "specs_status": ("status",), "specs_show": ("show",),
    "specs_section": ("section",), "specs_next": ("next",), "specs_epic_progress": ("status",),
    "specs_create": ("new",), "specs_section_write": ("section",), "specs_record": ("record",),
    "specs_task": ("task",), "specs_epic_add": ("epic", "add"),
    "specs_link_add": ("link", "add"), "specs_link_remove": ("link", "remove"),
    "specs_discover": ("discover",), "specs_promote": ("promote",), "specs_push": ("push",),
}
# Where two tools serve one verb path, the CLI option that sends a call to this one: its builder
# always passes it, and the other never does.
SELECTS = {"specs_epic_progress": "epic", "specs_section_write": "write"}


REPAIR = ("reload the MCP server (a deploy made after it started leaves its loaded modules older "
          "than the files on disk); if it persists, redeploy with `cq deploy --target <repo> "
          "--write` from the quenching checkout. Meanwhile the same verb answers through "
          "`.agents/quenching/bin/cq specs … --json`")


def core_failure(exc: Exception) -> dict:
    """The payload of a runtime that raised: the class and the message, and on an import the
    step that repairs it."""
    payload = {"ok": False, "code": "mcp-core-failure",
               "message": f"{type(exc).__name__}: {exc}"}
    if isinstance(exc, ImportError):
        payload["repair"] = REPAIR
    return payload


_HEALTH: list[dict] | None = None


def probe(stderr=None) -> list[dict]:
    """Import what the specs tools reach — the specs CLI and every verb's module — and
    keep the failures, one `{module, error, repair}` each; every failure goes to `stderr` when
    given. Resolving the verbs pins their modules in this process."""
    global _HEALTH
    failures = []
    try:
        cli = importlib.import_module("quenching.specs.commands.cli")
    except Exception as exc:  # named, never swallowed
        failures.append(("quenching.specs.commands.cli", exc))
    else:
        # Every verb the CLI mounts, not only the `COVERS` ones: a verb reached only through the
        # catalog (`reconcile`) would otherwise import on its first call, after a deploy may have
        # rewritten the disk under modules this process loaded earlier (a mixed runtime).
        for verb in dict.fromkeys([*(path[0] for path in COVERS.values()), *cli.DISPATCH]):
            try:
                cli.DISPATCH[verb]
            except Exception as exc:  # one broken verb never hides another
                target = dict.__getitem__(cli.DISPATCH, verb)
                module = target.partition(":")[0] if isinstance(target, str) else verb
                failures.append((module, exc))
    _HEALTH = [{"module": module, "error": f"{type(exc).__name__}: {exc}", "repair": REPAIR}
               for module, exc in failures]
    for failure in _HEALTH if stderr is not None else ():
        print(f"quenching mcp: specs tools cannot run — {failure['module']}: "
              f"{failure['error']}; {REPAIR}", file=stderr)
    return _HEALTH


def health() -> list[dict]:
    """The startup probe's failures; probed now when nothing probed yet."""
    return _HEALTH if _HEALTH is not None else probe()


def run_core(argv: list[str], root: str,
             stdin: str | None = None) -> tuple[int, dict | None, str]:
    """The CLI verb, in this process, with its output captured: `(exit code, payload, stderr)`.

    A runtime that raises (a module that does not import) is this call's refusal, never the
    protocol's `internal error`."""
    try:
        from quenching.specs.commands import cli   # lazy: cli mounts this module's `cmd_mcp`
        code, out, err = server.dispatch(cli.main, ["--root", root, *argv, "--json"], stdin)
    except Exception as exc:  # named in the payload, never swallowed
        return 2, core_failure(exc), ""
    try:
        payload = json.loads(out)
    except ValueError:
        payload = None
    return code, payload, err


_dump = server.dump


def _split_frontmatter(text: str) -> tuple[dict, str]:
    """`(metadata, body)`: the leading `---` block read as flat `key: value` lines."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    for end in range(1, len(lines)):
        if lines[end].strip() == "---":
            meta = {}
            for line in lines[1:end]:
                key, sep, value = line.partition(":")
                if sep and key.strip() and not key.startswith((" ", "\t")):
                    meta[key.strip()] = value.strip()
            return meta, "\n".join(lines[end + 1:]).lstrip("\n")
    return {}, text


def _docs_dir(root: str, *parts: str) -> str:
    return os.path.join(root, "docs", *parts)


def _inside(base: str, path: str) -> bool:
    base, path = os.path.realpath(base), os.path.realpath(path)
    return path.startswith(base + os.sep)


def _standard_files(root: str) -> list[str]:
    """Relative paths (no `.md`) of every standard that really lives under `docs/standards`."""
    base = _docs_dir(root, "standards")
    found = []
    for folder, dirs, files in os.walk(base, followlinks=False):
        dirs.sort()
        for name in sorted(files):
            full = os.path.join(folder, name)
            if name.endswith(".md") and _inside(base, full) and os.path.isfile(full):
                found.append(os.path.relpath(full, base)[:-3].replace(os.sep, "/"))
    return found


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as handle:
        return handle.read()


def _cut(text: str, mime: str, hint: str) -> tuple[str, str]:
    """`(mime, text)` bounded by `MAX_CHARS`; above it the answer says it was cut."""
    if len(text) <= MAX_CHARS:
        return mime, text
    return "application/json", _dump({"ok": True, "truncated": True, "chars": len(text),
                                      "kept": MAX_CHARS, "hint": hint,
                                      "text": text[:MAX_CHARS]})


def list_resources(root: str) -> list[dict]:
    items = [{"uri": "quenching://config", "name": "config",
              "title": "Specs service configuration",
              "description": "The repository's specs configuration (`cq specs config`): "
                             "backend, hooks, profiles.",
              "mimeType": "application/json"}]
    glossary = _docs_dir(root, "glossary.md")
    if os.path.isfile(glossary):
        items.append({"uri": "quenching://glossary", "name": "glossary",
                      "title": "OKF glossary",
                      "description": "The term list; read `?term=<term>` for the entries.",
                      "mimeType": "application/json"})
    files = _standard_files(root)
    if files:
        items.append({"uri": "quenching://standards", "name": "standards",
                      "title": "Standards index",
                      "description": "Every standard under docs/standards with its authority.",
                      "mimeType": "application/json"})
    for rel in files:
        meta, _ = _split_frontmatter(_read_text(_docs_dir(root, "standards", rel + ".md")))
        description = meta.get("description", "")
        if meta.get("authority"):
            description = f"[{meta['authority']}] {description}".strip()
        items.append({"uri": f"quenching://standards/{rel}", "name": rel,
                      "title": meta.get("title") or rel, "description": description,
                      "mimeType": "text/markdown"})
    return items


def resource_templates() -> list[dict]:
    return [{"uriTemplate": "quenching://standards/{path}{?section}", "name": "standard",
             "title": "A standard, whole when small, else by section",
             "mimeType": "text/markdown"},
            {"uriTemplate": "quenching://glossary{?term}", "name": "glossary-term",
             "title": "Glossary entries by term", "mimeType": "text/markdown"}]


_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")


def _norm_heading(name: str) -> str:
    return " ".join(name.strip().lstrip("#§").strip().split()).casefold()


def markdown_sections(text: str) -> list[dict]:
    """Every heading with the body it owns (to the next heading of the same level or shallower);
    a fenced block is never read as a heading. The slice this module ships in carries no
    `components` pillar, so the rule is restated here."""
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for end in range(1, len(lines)):
            if lines[end].strip() == "---":
                lines = lines[end + 1:]
                break
    heads, fence = [], None
    for lineno, line in enumerate(lines):
        mark = _FENCE.match(line)
        if mark:
            ticks = mark.group(1)
            if fence is None:
                fence = ticks[0] * len(ticks)
            elif ticks[0] == fence[0] and len(ticks) >= len(fence):
                fence = None
            continue
        found = None if fence else _HEADING.match(line)
        if found:
            heads.append({"level": len(found.group(1)), "heading": found.group(2).strip(),
                          "lineno": lineno})
    for i, head in enumerate(heads):
        end = next((n["lineno"] for n in heads[i + 1:] if n["level"] <= head["level"]),
                   len(lines))
        head["body"] = "\n".join(lines[head["lineno"] + 1:end]).strip("\n")
    return heads


def select_sections(heads: list[dict], wanted: list[str]) -> tuple[list[dict], list[str]]:
    """The asked sections in order and the names that resolved to nothing: an exact name wins,
    else a UNIQUE prefix; duplicates resolve to the first."""
    index: dict[str, dict] = {}
    for head in heads:
        index.setdefault(_norm_heading(head["heading"]), head)
    got, missing = [], []
    for name in wanted:
        key = _norm_heading(name)
        head = index.get(key)
        if head is None:
            hits = [v for k, v in index.items() if k.startswith(key)]
            head = hits[0] if len(hits) == 1 else None
        (got.append(head) if head else missing.append(name))
    return got, missing


def _outline(heads: list[dict]) -> list[dict]:
    return [{"level": h["level"], "heading": h["heading"], "chars": len(h["body"])}
            for h in heads]


def _read_config(root: str) -> tuple[str, str]:
    code, payload, stderr = run_core(["config"], root)
    if payload is None or code > 1:
        raise ResourceError(NOT_FOUND, stderr or "the core answered with no JSON")
    return _cut(_dump(payload), "application/json", "the configuration is above the ceiling")


def _read_standards_index(root: str) -> tuple[str, str]:
    rows = []
    for rel in _standard_files(root):
        meta, _ = _split_frontmatter(_read_text(_docs_dir(root, "standards", rel + ".md")))
        rows.append({"uri": f"quenching://standards/{rel}", "title": meta.get("title"),
                     "authority": meta.get("authority")})
    return _cut(_dump({"ok": True, "count": len(rows), "standards": rows}), "application/json",
                "read one standard instead")


def _read_standard(root: str, rel: str, query: dict) -> list[tuple[str, str]]:
    if not RESOURCE_PATH.match(rel) or any(p in ("", ".", "..") for p in rel.split("/")):
        raise ResourceError(BAD_PARAMS, "not a standard path")
    base = _docs_dir(root, "standards")
    full = os.path.join(base, *rel.split("/")) + ".md"
    if not _inside(base, full) or not os.path.isfile(full):
        raise ResourceError(NOT_FOUND, f"no such standard: {rel}")
    text = _read_text(full)
    meta, body = _split_frontmatter(text)
    heads = markdown_sections(text)
    wanted = query.get("section")
    if wanted:
        got, missing = select_sections(heads, wanted)
        if missing:
            raise ResourceError(BAD_PARAMS, "no such section: " + "; ".join(missing)
                                + " — read the standard without `section` for its outline")
        merged = "\n\n".join(f"{'#' * h['level']} {h['heading']}\n\n{h['body']}".rstrip()
                             for h in got)
        return [_cut(merged, "text/markdown", "ask for fewer sections")]
    outline = _dump({"ok": True, "title": meta.get("title"), "authority": meta.get("authority"),
                     "chars": len(body), "outline": _outline(heads)})
    if len(body) <= DOC_WHOLE:
        return [("text/markdown", body), ("application/json", outline)]
    note = _dump({"ok": True, "title": meta.get("title"), "authority": meta.get("authority"),
                  "chars": len(body), "truncated": True,
                  "hint": "above the document ceiling: ask `?section=<heading>` for one section",
                  "outline": _outline(heads)})
    return [_cut(note, "application/json", "ask for one section")]


def _glossary_entries(text: str) -> list[tuple[str, str]]:
    """`(term, entry text)` for each bullet; an indented line continues the entry above it."""
    entries: list[tuple[str, list[str]]] = []
    open_entry = False
    for line in text.splitlines():
        found = GLOSSARY_ENTRY.match(line)
        if found:
            entries.append(((found.group("linked") or found.group("plain")).strip(), [line]))
            open_entry = True
        elif open_entry and line.startswith((" ", "\t")) and line.strip():
            entries[-1][1].append(line)
        else:
            open_entry = False
    return [(term, "\n".join(lines)) for term, lines in entries]


def _read_glossary(root: str, query: dict) -> tuple[str, str]:
    path = _docs_dir(root, "glossary.md")
    if not os.path.isfile(path):
        raise ResourceError(NOT_FOUND, "this repository has no docs/glossary.md")
    entries = _glossary_entries(_read_text(path))
    terms = query.get("term")
    if not terms:
        return _cut(_dump({"ok": True, "count": len(entries), "terms": [t for t, _ in entries],
                           "hint": "read `quenching://glossary?term=<term>` for the entries"}),
                    "application/json", "ask for a term")
    if len(terms) > MAX_TERMS:
        raise ResourceError(BAD_PARAMS, f"at most {MAX_TERMS} terms per read")
    chosen, missing = [], []
    for term in terms:
        key = " ".join(term.split()).casefold()
        hits = [e for e in entries if e[0].casefold() == key] \
            or [e for e in entries if e[0].casefold().startswith(key)]
        (chosen.extend(h for h in hits if h not in chosen) if hits and key else missing.append(term))
    if missing:
        raise ResourceError(BAD_PARAMS, "no glossary entry for: " + "; ".join(missing)
                            + " — read `quenching://glossary` for the terms")
    return _cut("\n".join(text for _, text in chosen), "text/markdown", "ask for fewer terms")


def read_resource(uri, root: str) -> list[dict]:
    """The `contents` of one `resources/read`. Raises `ResourceError`."""
    if not isinstance(uri, str) or len(uri) > 500:
        raise ResourceError(BAD_PARAMS, "`uri` must be a string")
    try:
        parts = urlsplit(uri)
        query = parse_qs(parts.query, keep_blank_values=True, strict_parsing=bool(parts.query))
    except ValueError:
        raise ResourceError(BAD_PARAMS, "malformed uri") from None
    name, rest = parts.netloc, parts.path.lstrip("/")
    if parts.scheme != RESOURCE_SCHEME or name not in ("config", "glossary", "standards"):
        raise ResourceError(NOT_FOUND, f"unknown resource: {uri}")
    allowed = {"config": (), "glossary": ("term",), "standards": ("section",)}[name]
    if set(query) - set(allowed) or (name != "standards" and rest):
        raise ResourceError(BAD_PARAMS, f"`{name}` does not take that part of the uri")
    if name == "config":
        pairs = [_read_config(root)]
    elif name == "glossary":
        pairs = [_read_glossary(root, query)]
    elif not rest:
        if query:
            raise ResourceError(BAD_PARAMS, "the standards index takes no `section`")
        pairs = [_read_standards_index(root)]
    else:
        pairs = _read_standard(root, rest, query)
    return [{"uri": uri, "mimeType": mime, "text": text} for mime, text in pairs]


def _guard(payload: dict) -> dict:
    return server.guard(payload, "narrow the call: fewer headings, `specs_show` with `tasks`, "
                                 "or a smaller `limit`")


def _refusal(code: str, message: str) -> tuple[dict, bool]:
    return {"ok": False, "code": code, "message": message}, True


def _reject_unknown(schema: dict, args: dict) -> None:
    """Refuse an argument the tool's `inputSchema` does not declare, never ignore it: a dropped
    argument answers a different question than the one asked, and `ok: true` hides it."""
    if not isinstance(args, dict):
        raise ToolArgs("`arguments` must be an object")
    unknown = sorted(set(args) - set(schema["properties"]))
    if unknown:
        raise ToolArgs(
            f"unknown argument(s): {', '.join(unknown)}; this server (quenching "
            f"{VERSION}) accepts: {', '.join(sorted(schema['properties']))}. If the repository's "
            "source declares it, the loaded server is older: reload the MCP server")


# The specs tools' synonyms, as `catalog.SYNONYMS` for the catalog's rows.
SYNONYMS = {"specs_task": {"sha": "commit"}, "specs_epic_progress": {"spec": "epic"},
            "specs_section": dict.fromkeys(("name", "section", "sections"), "headings")}
# The arguments that ask for sections, under the canonical name or a synonym.
SECTION_NAMES = (*SYNONYMS["specs_section"], "headings", "heading")
# Read verbs the published list does not carry: each runs `section` when one is asked, else the
# read named here (None: the call has no single meaning).
READ_VERBS = {"specs_read": "specs_show", "specs_section_read": None, "specs_get": None}


def _canonical(name: str, args: dict) -> dict:
    """`args` with this tool's synonyms renamed to its own argument names."""
    if name not in SYNONYMS or not isinstance(args, dict):
        return args
    from quenching.mcp import catalog   # lazy: the catalog imports this module
    return catalog.canonical(SYNONYMS[name], args)


def call_write(name: str, args: dict, root: str, session: Session) -> tuple[dict, bool]:
    _, schema, build, stdin, gate, pre = WRITES[name]
    try:
        args = _canonical(name, args)
        _reject_unknown(schema, args)
        root = server.call_root(args, root, repository=True)
        argv = build(args)
        body = stdin(args) if stdin else None
        question = gate(args) if gate else None
        refused = pre(args, root) if pre else None
    except ToolArgs as exc:
        return _refusal("mcp-bad-arguments", str(exc))
    if refused is not None:
        return refused, True
    if question is not None:
        answer = session.confirm(question)
        if answer is None:
            return _refusal("mcp-confirmation-unavailable",
                            "this move needs the human's confirmation and the client cannot ask "
                            "(no `elicitation` capability); a person does it, by CLI or portal")
        if not answer:
            return _refusal("mcp-confirmation-refused", "the human did not confirm; nothing changed")
    code, payload, stderr = run_core(argv, root, body)
    if payload is None:
        return {"ok": False, "code": "mcp-core-failure", "exit": code,
                "message": stderr or "the core answered with no JSON"}, True
    return _guard(payload), code > 1 or payload.get("ok") is False


def _read_call(verb: str, args: dict) -> str:
    """The canonical `specs_read` call, ready to send."""
    given = "".join(f", {key}={json.dumps(args[key], ensure_ascii=False)}"
                    for key in ("spec", "headings", "moment", "scope", "tasks", "full", "root")
                    if args.get(key) is not None)
    return f'specs_read(verb="{verb}"{given})'


def _reading(name: str, args: dict) -> tuple[str, dict, str | None]:
    """`(tool, arguments, canonical call)` of a read: a call with one meaning is rewritten to the
    read that answers it (the third item names it), before that read's own validation; one that
    contradicts itself is refused with the call ready. Every other call passes as it came."""
    if name not in ("specs_show", "specs_section", *READ_VERBS):
        return name, args, None
    if not isinstance(args, dict):
        return READ_VERBS.get(name) or name, args, None
    given = [key for key in args if key in SECTION_NAMES and args[key] is not None]
    moment = args.get("moment")
    if name == "specs_section":
        if not set(given) & set(SYNONYMS[name]):
            return name, args, None
    elif not given and moment is None:
        if name == "specs_show":
            return name, args, None
        if READ_VERBS[name] is None:
            raise ToolArgs(f"`{name[len('specs_'):]}` names no section; for the spec's map call "
                           f"{_read_call('show', {'spec': args.get('spec')})}")
        return READ_VERBS[name], args, _read_call("show", args)
    rest = {key: value for key, value in args.items()
            if key not in (*SECTION_NAMES, "tasks", "full")}
    asked = [(_headings({"headings": args[key]}) or "").split(",") for key in given]
    if asked:
        rest["headings"] = list(dict.fromkeys(h for headings in asked for h in headings))
    ready = {key: value for key, value in rest.items() if not (asked and key == "moment")}
    ready = _read_call("section", ready)
    if any(headings != asked[0] for headings in asked):
        raise ToolArgs(f"`{'`, `'.join(given)}` differ: give `headings`, as in {ready}")
    if asked and moment is not None:
        raise ToolArgs(f"give the headings or `moment`, not both: {ready}")
    if args.get("tasks") or args.get("full") not in (None, False):
        raise ToolArgs(f"`tasks` and `full` belong to `show`; for the section call {ready}")
    return "specs_section", rest, ready


def call_tool(name: str, args: dict, root: str,
              session: Session | None = None) -> tuple[dict, bool]:
    """`(payload, is_error)` for one tool call. Raises KeyError for an unknown tool."""
    held = server.CALLER_ROOT.set(args.get("root") if isinstance(args, dict) else None)
    try:
        return _call_tool(name, args, root, session)
    finally:
        server.CALLER_ROOT.reset(held)


def _call_tool(name: str, args: dict, root: str, session: Session | None) -> tuple[dict, bool]:
    if name in WRITES:
        return call_write(name, args, root, session or Session())
    try:
        name, args, call = _reading(name, args)
    except ToolArgs as exc:
        return {"ok": False, "code": "mcp-bad-arguments", "message": str(exc)}, True
    payload, failed = _call_read(name, args, root)
    return ({**payload, "canonicalCall": call} if call else payload), failed


def _call_read(name: str, args: dict, root: str) -> tuple[dict, bool]:
    _, schema, build, page_key = TOOLS[name]
    try:
        args = _canonical(name, args)
        _reject_unknown(schema, args)
        root = server.call_root(args, root)
        argv = build(args)
    except ToolArgs as exc:
        return {"ok": False, "code": "mcp-bad-arguments", "message": str(exc)}, True
    code, payload, stderr = run_core(argv, root)
    if payload is None:
        return {"ok": False, "code": "mcp-core-failure", "exit": code,
                "message": stderr or "the core answered with no JSON"}, True
    if page_key is None and name == "specs_next" and "candidates" in payload:
        page_key = "candidates"
    if page_key:
        try:
            payload = _paged(payload, page_key, args)
        except ToolArgs as exc:
            return {"ok": False, "code": "mcp-bad-arguments", "message": str(exc)}, True
    if name == "specs_section":
        payload = shorten.one_section(payload)
    elif name == "specs_show":
        payload = shorten.document(payload, args.get("root"))
    return _guard(payload), code > 1


def list_tools() -> list[dict]:
    return [{"name": name, "description": spec[0], "inputSchema": spec[1],
             "annotations": {"readOnlyHint": True, "destructiveHint": False,
                             "idempotentHint": True, "openWorldHint": False}}
            for name, spec in TOOLS.items()] + [
           {"name": name, "description": spec[0], "inputSchema": spec[1],
            "annotations": {"readOnlyHint": False, "destructiveHint": spec[4] is not None,
                            "idempotentHint": False, "openWorldHint": name in EXTERNAL}}
           for name, spec in WRITES.items()]


class _Surface:
    """The specs tables as a surface of the common core; every hook reads this module's globals,
    so a replaced `run_core` or table is what the protocol serves."""

    name = "quenching-specs"

    @staticmethod
    def has_tool(name: str) -> bool:
        return name in TOOLS or name in WRITES or name in READ_VERBS

    @staticmethod
    def list_tools() -> list[dict]:
        return list_tools()

    @staticmethod
    def call_tool(name, args, root, session):
        return call_tool(name, args, root, session)

    @staticmethod
    def list_resources(root):
        return list_resources(root)

    @staticmethod
    def resource_templates():
        return resource_templates()

    @staticmethod
    def read_resource(uri, root):
        return read_resource(uri, root)

    @staticmethod
    def health():
        return health()


SURFACE = _Surface()


def handle(message, root: str, session: Session | None = None):
    """One JSON-RPC message in, its response out (`None` for a notification)."""
    return server.handle(message, root, session, SURFACE)


def serve(root: str, stdin=None, stdout=None) -> int:
    """The stdio loop: one JSON message per line until EOF."""
    return server.serve(root, SURFACE, stdin, stdout)


def cmd_mcp(args, root: str, out) -> int:
    # Same reason as `cmd_serve`: `specs_push` runs the git store's push in this process, and
    # `_git` inherits the environment rather than taking one.
    os.environ.setdefault("GIT_TERMINAL_PROMPT", "0")
    # A long-lived process keeps merged PR lookups. Resolved at run time, as the specs CLI
    # resolves its verbs, so the static import graph the affected-test selector reads does not
    # tie every catalog consumer to the epic reader.
    from quenching.mcp import grouped, stale   # lazy: the grouped surface imports the catalog
    guard = stale.Guard(["--root", os.path.abspath(root), "specs", "mcp"])
    importlib.import_module("quenching.specs.commands.epic").remember_merged()
    probe(sys.stderr)
    guard.preload()
    return server.run_stdio(root, grouped.GroupedSurface(SURFACE), guard)

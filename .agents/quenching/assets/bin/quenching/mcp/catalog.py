"""The `quenching-mcp` catalog: a closed list of CLI verbs, each one MCP tool.

Every row is `name -> (pillar, verb path, class)`. Nothing else is hand-written: the tool's
`inputSchema` is derived from the pillar's own `build_parser()`, walked along the verb path, so a
new flag on a catalogued verb shows up in the tool with no edit here, and a new verb shows up only
when it gets its row.

* Closed: the argv is built only from the schema's properties (`additionalProperties: false`), so
  no argument reaches a verb or a flag the row does not name. `--json` is the server's; `--root`
  is the server's workspace unless the call names its own `root`, which is validated
  (`server.call_root`) and becomes both the verb's `--root` and the dispatch's cwd.
* Classes: `read` (`readOnlyHint`), `write` (changes the workspace or the specs store) and
  `external` (leaves the machine: `openWorldHint`, `destructiveHint` where the row says so). The
  class is what a sub-agent grant is given by.
* Absent pillar: a row whose pillar is not present in this process is not published at all.
* Error: a `read` is an error only above exit 1 (1 is findings); any other class also on
  `ok: false`, unless the row's `waits` names the payload's `reason`.
* Dispatch: in-process, through the `cq` router's own `main`, with the workspace as cwd; a verb
  that declares `--json` answers with its payload, any other with `{ok, exit, text}`.
"""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import re
import sys
from importlib.machinery import SourceFileLoader
from typing import NamedTuple

from quenching.common.output import CliHelp, comma_list
from quenching.mcp import server, shorten
from quenching.mcp.server import ToolArgs

ROUTER_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), "cq")
# The named mounts a repository may declare in `shared.mcp.mount`: each is the set of pillars the
# server publishes, and `core` is the set a spec cycle reaches through MCP. The deploy expands the
# name into the registered argv (`cq mcp --only specs,git,components`), so the file says what it
# mounts instead of hiding a shorthand. `all` and `specs` are the two forms that predate the table.
MOUNTS = {"core": ("specs", "git", "components")}
SERVER_OWNED = {"root", "json", "help", "version"}
# Destinations that carry a spec id: published as string|integer, an integer coerced to its string.
SPEC_ID_DESTS = {"spec", "spec_id", "claim_id"}
# A name other verbs use, read as this verb's own (`name -> {synonym: canonical}`). Applied before
# validation and left out of the published schema, so the list and the prose teach one name.
SYNONYMS = {
    **{f"specs_claim_{v}": {"spec": "claim_id"} for v in ("acquire", "renew", "release")},
    **{f"git_history_{v}": {"range": "revs"} for v in ("log", "show", "diff")},
}
# What a call that omits an argument means, where the CLI's parser requires it (`name -> {dest: value}`).
DEFAULTS = {"git_history_log": {"revs": ["HEAD"]}}
# A pillar whose `--root` names something narrower than the workspace (`components`: the surface
# root holding commands/) gets no `--root`; the workspace reaches it as the cwd, from which its own
# default discovery (nearest `.claude/` upward) runs.
ROOT_BY_CWD = {"components"}
CLASSES = ("read", "write", "external")


class Row(NamedTuple):
    pillar: str
    path: tuple[str, ...]
    cls: str
    destructive: bool = False
    hidden: frozenset = frozenset()   # parser dests the tool never publishes
    open_world: bool = False          # a read row whose verb reads the remote: `openWorldHint`
    source: str | None = None         # the dest the tool requires: the CLI's default is stdin
    waits: frozenset = frozenset()    # `reason`s of an `ok: false` that only says "not yet"


def _rows(pillar: str, cls: str, *paths: str) -> dict[str, Row]:
    return {"_".join((pillar, *p.split())).replace("-", "_"): Row(pillar, tuple(p.split()), cls)
            for p in paths}


CATALOG: dict[str, Row] = {
    **_rows("components", "read", "read", "lint", "doctor", "session list", "session digest",
            "session cost", "session cache", "session context", "session live", "session memory"),
    **_rows("components", "write", "registry reindex"),
    # Reads the target and builds its `ciclo` fixture in the temp area: nothing lands in the target.
    **_rows("components", "read", "bench"),
    **_rows("knowledge", "read", "validate", "status"),
    **_rows("knowledge", "write", "project", "listing"),
    **_rows("git", "read", "base", "state", "conventions", "history log", "history show",
            "history diff", "audit", "stale", "pr probe", "pr view", "pr checks"),
    # `--probe-claims` writes a ref to the remote: a read grant never reaches it.
    # `--delete` removes files outside the repository: the CLI's, behind the shell permission.
    "git_builds": Row("git", ("builds",), "read", False, frozenset({"delete"})),
    "git_preflight": Row("git", ("preflight",), "read", False, frozenset({"probe_claims"})),
    # `--renew` pushes the reservation to the remote, which a write tool never reaches.
    "git_commit": Row("git", ("commit",), "write", hidden=frozenset({"renew"})),
    **_rows("git", "write", "worktree link", "worktree add", "specs", "workarea"),
    **_rows("git", "external", "push", "pr create", "pr record"),
    # `spec` stamps the `merge` record once the PR merged, as the CLI's `--spec` does: the
    # record is not a gated decision (the approval already covers the close-out).
    "git_pr_merge": Row("git", ("pr", "merge"), "external", True,
                        waits=frozenset({"pending", "queued", "unknown"})),
    "git_worktree_retire": Row("git", ("worktree", "retire"), "write", True),
    "git_prune": Row("git", ("prune",), "external", True),
    # The release notes (spec 2630): `draft --write` and `tag` write the checkout, `publish` the provider.
    **_rows("git", "write", "release draft", "release tag"),
    **_rows("git", "external", "release push", "release publish"),
    # Where a release stands (spec 2701): it fetches the remote and reads the store.
    "git_release_status": Row("git", ("release", "status"), "read", open_world=True),
    # The selective promotion (spec 2696): the inventory reads the fetched refs, nothing remote.
    **_rows("git", "read", "inventory"),
    # A hotfix's preflight commands, listed for the agent; the primary brought back by PR (spec 2699).
    **_rows("git", "read", "hotfix-checks"),
    **_rows("git", "external", "back-merge"),
    # Cuts and fills the promotion branch in the checkout; the push stays `git_external`'s.
    **_rows("git", "write", "promotion-branch"),
    # The release window (spec 2698) is a ref of the `origin`: opening and closing it are pushes.
    **_rows("git", "external", "window open", "window close"),
    "git_window_show": Row("git", ("window", "show"), "read", open_world=True),
    "git_window_check": Row("git", ("window", "check"), "read", open_world=True),
    **_rows("config", "read", "show", "check", "host"),
    **_rows("config", "write", "init"),
    **_rows("ops", "read", "doctor", "status"),
    **_rows("ops", "write", "registry"),
    **_rows("proof", "read", "doctor", "status"),
    **_rows("proof", "write", "ratchet"),
    **_rows("delivery", "read", "doctor", "status"),
    **_rows("toolchain", "read", "doctor", "status"),
    **_rows("design", "read", "doctor", "status"),
    **_rows("design", "write", "build"),
    **_rows("security", "read", "audit", "status"),
    **_rows("opensource", "read", "doctor", "status", "readiness"),
    **_rows("opensource", "write", "apply"),
    # The verbs skill and agent bodies cite beyond the hand-written specs tools.
    **_rows("specs", "read", "config", "validate", "parallel", "estimate", "handoff facts",
            "artifact list"),
    # The store's directory and the current actor (spec 751): reads of `load_config` alone.
    **_rows("specs", "read", "people", "teams", "whoami"),
    # The role policy over the write verbs and what the current actor may do (spec 756).
    **_rows("specs", "read", "roles"),
    # The management activity feed the git store records (spec 755).
    **_rows("specs", "read", "activity"),
    # Who answers for a spec and where it sits (spec 752).
    **_rows("specs", "write", "team", "area", "owner", "assignees"),
    **_rows("specs", "read", "areas"),
    # Which milestone a spec delivers (spec 753); iterations left with spec 2613.
    **_rows("specs", "write", "milestone", "milestone-set", "milestone-order"),
    # The declared epic (spec 2756).
    **_rows("specs", "write", "level"),
    **_rows("specs", "read", "milestones"),
    # Objectives and their key results (spec 2796).
    **_rows("specs", "write", "okr-set", "okr-link"),
    **_rows("specs", "read", "okrs"),
    # Projects, the store element that links epics, milestones and specs (spec 2788).
    **_rows("specs", "write", "project-set"),
    # Human steps: work no agent builds and a spec waits for (spec 2889).
    **_rows("specs", "write", "step-set"),
    **_rows("specs", "read", "steps"),
    # Several specs to milestones and projects in one commit (spec 2794).
    **_rows("specs", "write", "place"),
    **_rows("specs", "read", "projects"),
    # Notes between the agents and the managers, with each person's read marks (spec 2792).
    **_rows("specs", "write", "note", "note-read"),
    **_rows("specs", "read", "notes"),
    # The class of service and the committed due date (spec 758).
    **_rows("specs", "write", "service", "due"),
    # Agent time and human attention: reads with no value, fixes or withdraws with one.
    **_rows("specs", "write", "effort"),
    # What kind of work a spec is (spec 2757): a key of `workItemTypes`.
    **_rows("specs", "write", "type"),
    **_rows("specs", "read", "rank"),
    **_rows("specs", "read", "waiting"),
    # Flow metrics and the probabilistic forecast over the store's history (spec 754).
    **_rows("specs", "read", "flow", "forecast"),
    # The chat context: one bounded snapshot over the reads above (spec 757).
    **_rows("specs", "read", "context"),
    # `--out` would write a file from a read tool: the artifact comes back in the payload.
    "specs_artifact_read": Row("specs", ("artifact", "read"), "read", hidden=frozenset({"out"})),
    **_rows("specs", "write", "reconcile", "tags", "verification"),
    # A call has no stdin: without its source the verb would store an empty text.
    "specs_artifact_write": Row("specs", ("artifact", "write"), "write", source="from_path"),
    # `--push` would publish from a write tool: publishing stays `specs_push`'s.
    "specs_handoff_write": Row("specs", ("handoff", "write"), "write",
                               hidden=frozenset({"push"})),
    "specs_artifact_rm": Row("specs", ("artifact", "rm"), "write", True),
    **_rows("components", "read", "status"),
    **_rows("components", "write", "bridge", "migrate"),
    **_rows("proof", "write", "readme"),
    **_rows("git", "read", "worktree slots"),
    **_rows("git", "write", "refresh"),
    # `--remote` stays on the CLI for both slot verbs (`coverage.OMITTED`).
    "git_worktree_acquire": Row("git", ("worktree", "acquire"), "write",
                                hidden=frozenset({"remote"})),
    "git_worktree_release": Row("git", ("worktree", "release"), "write", True,
                                hidden=frozenset({"remote"})),
    **_rows("design", "write", "render", "import"),
    # The verbs the align and genre flows cite behind a launch-time `--root`, which the coverage
    # scan did not see before it skipped the flag.
    **_rows("ops", "read", "inventory"),
    **_rows("proof", "read", "inventory"),
    **_rows("design", "write", "align", "genre new"),
    # `--pre-push` reads the commits from stdin: a call has none, and the scan of nothing is clean.
    "security_leak": Row("security", ("leak",), "read", hidden=frozenset({"pre_push"})),
    # The verbs `references/**` cites beyond the skill and agent bodies.
    **_rows("specs", "read", "doctor", "schedule"),
    **_rows("specs", "write", "title", "depends"),
    **_rows("config", "read", "schema"),
    **_rows("config", "write", "set"),
    # A build's reservation lives on the `origin`: every change to it is a push.
    "specs_claim_list": Row("specs", ("claim", "list"), "read", open_world=True),
    **_rows("specs", "external", "claim acquire", "claim renew"),
    "specs_claim_release": Row("specs", ("claim", "release"), "external", True),
    # The test-cost gate (spec 2697) runs the target's estimator, which may reach its cluster;
    # it writes nothing, the record and the artifact are the release flow's.
    **_rows("specs", "external", "test-cost"),
    # `--overwrite` discards recorded numbers: a person types it on the CLI.
    "specs_agent_time": Row("specs", ("agent-time",), "write",
                            hidden=frozenset({"opencode_db", "overwrite"})),
}


def canonical(synonyms: dict[str, str], args: dict) -> dict:
    """`args` with each synonym renamed to the verb's own argument; the two with different values
    are refused. A single revision given as `range` becomes the array `revs` takes."""
    for other, own in synonyms.items():
        if other not in args:
            continue
        args = dict(args)
        value = args.pop(other)
        if value is None:
            continue
        if own == "revs" and isinstance(value, str):
            value = [value]
        mine = args.get(own)
        if mine is not None and mine != value and str(mine) != str(value):
            raise ToolArgs(f"`{other}` is another name for `{own}` and they differ: give `{own}`")
        args[own] = value
    return args


def _logical(row: Row) -> str:
    return "_".join((row.pillar, *row.path)).replace("-", "_")


def verb_names(prefix: tuple[str, ...] = ()) -> list[str]:
    """The logical tools (`<pillar>_<verb>`) a `cq <prefix…>` citation covers: every catalog row and
    hand-written specs tool whose verb path starts with `prefix` (empty: all of them), sorted. The
    one map from a `cq` citation to a verb — the coverage scan, the citation lint and the session
    metrics read it."""
    from quenching.specs import mcp as specs_mcp
    paths = {name: (row.pillar, *row.path) for name, row in CATALOG.items()}
    paths.update({name: ("specs", *path) for name, path in specs_mcp.COVERS.items()})
    return sorted(name for name, path in paths.items() if path[:len(prefix)] == tuple(prefix))


def tool_names(prefix: tuple[str, ...] = ()) -> list[str]:
    """The published tools (`<pillar>_<class>`) a `cq <prefix…>` grant covers: the groups of
    `verb_names(prefix)`, sorted. What the deploy's grants name."""
    from quenching.mcp import grouped
    return sorted({grouped.group_of(name) for name in verb_names(prefix)})


_router = None


def router():
    """The `cq` router, loaded from its file: the one table of pillars and of what is present."""
    global _router
    if _router is None:
        loader = SourceFileLoader("quenching_cq_router", ROUTER_PATH)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        _router = importlib.util.module_from_spec(spec)
        loader.exec_module(_router)
    return _router


class Verb(NamedTuple):
    parser: argparse.ArgumentParser
    fixed: dict[str, str]        # positional dest -> the value the verb path fills in
    help: str
    hidden: frozenset = frozenset()
    source: str | None = None


def _subparsers(parser: argparse.ArgumentParser):
    return next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)


def _pillar_parser(pillar: str) -> argparse.ArgumentParser:
    built = importlib.import_module(router().PILLARS[pillar].module).build_parser()
    return built[0] if isinstance(built, tuple) else built


def resolve(row: Row, parser: argparse.ArgumentParser | None = None) -> Verb:
    """Walk the pillar's parser (built here unless given) along the verb path. A path element no
    subparser names fills the first positional whose `choices` carry it (`git worktree add`,
    `security audit`)."""
    parser, fixed, help_text = parser or _pillar_parser(row.pillar), {}, ""
    for word in row.path:
        subs = _subparsers(parser)
        if subs is not None and word in subs.choices:
            help_text = next((c.help for c in subs._choices_actions if c.dest == word), "") or ""
            parser = subs.choices[word]
            continue
        slot = next((a for a in parser._actions if not a.option_strings and a.dest not in fixed
                     and a.choices and word in a.choices), None)
        if slot is None:
            raise LookupError(f"{row.pillar} has no verb {' '.join(row.path)!r}")
        fixed[slot.dest] = word
    for dest, word in fixed.items():
        own = _own_help(next(a for a in parser._actions if a.dest == dest), word)
        help_text = own or help_text
    return Verb(parser, fixed, help_text or parser.description or "", row.hidden,
                row.source)


# A sub-verb of a shared parser documents itself in the help text: the positional's help names each
# choice as `verb: what it does;` and an option's help is clauses opening with the verbs they serve
# (`acquire:`, `add/retire:`, `acquire --wait:`); an option with no clause serves every verb.
_CLAUSE = re.compile(r"(?:^|; )([a-z]+(?:/[a-z]+)*)(?: --[a-z-]+)?: ")


def _clauses(text: str) -> list[tuple[list[str], str]]:
    parts = _CLAUSE.split(" ".join((text or "").split()))
    return [(parts[i].split("/"), parts[i + 1].strip()) for i in range(1, len(parts) - 1, 2)]


def _own_help(action: argparse.Action, word: str) -> str:
    """The clause of a positional's help that describes `word`, else empty."""
    return next((body for verbs, body in _clauses(action.help) if word in verbs), "")


def _serves(action: argparse.Action, fixed: dict[str, str]) -> bool:
    """False when the option's help scopes it to verbs that do not include the one in `fixed`."""
    clauses = _clauses(action.help) if action.option_strings else []
    return not clauses or not fixed or any(w in v for v, _ in clauses for w in fixed.values())


def _declares(parser: argparse.ArgumentParser, flag: str) -> bool:
    return any(flag in a.option_strings for a in parser._actions)


def _arguments(verb: Verb) -> list[argparse.Action]:
    # The positional `spec_id` is the CLI's alias of `--spec` (one id, two shapes); the tool
    # publishes `spec` alone, so a schema never carries the same argument twice.
    alias = {"spec_id"} if _declares(verb.parser, "--spec") else set()
    return [a for a in verb.parser._actions
            if not isinstance(a, (argparse._HelpAction, argparse._VersionAction,
                                  argparse._SubParsersAction))
            and a.dest not in SERVER_OWNED and a.dest not in verb.fixed
            and a.dest not in verb.hidden and a.dest not in alias and _serves(a, verb.fixed)]


def _is_id(action: argparse.Action) -> bool:
    """A spec id by its destination, or by the parser's own `spec_id` mark where the name (`add`,
    `remove`) means other things on other verbs."""
    return action.dest in SPEC_ID_DESTS or getattr(action, "spec_id", False)


def _scalar(action: argparse.Action) -> dict:
    if action.type is int:
        return {"type": "integer"}
    if action.type is float:
        return {"type": "number"}
    return {"type": "string"}


def _many(action: argparse.Action) -> bool:
    return isinstance(action, argparse._AppendAction) or action.nargs in ("+", "*")


_SENTENCE_END = re.compile(r"(?<!\be\.g)(?<!\bi\.e)(?<!\betc)(?<!\bvs)[.!?](?=\s)|;\s")


def first_sentence(text: str) -> str:
    """The schema's description of one property: its first sentence or first `;` clause. The whole `--help` stays on
    the CLI; the MCP schema is read to choose a tool, not to learn its edge cases."""
    flat = " ".join(text.split())
    end = _SENTENCE_END.search(flat)
    return flat[:end.start() + (end.group()[0] != ";")].rstrip() if end else flat


def _property(action: argparse.Action, fixed: dict[str, str] | None = None) -> dict:
    if isinstance(action, (argparse._StoreTrueAction, argparse._StoreFalseAction)):
        prop = {"type": "boolean"}
    else:
        item = _scalar(action)
        if action.choices:
            item = {**item, "enum": list(action.choices)}
        elif _is_id(action) and item["type"] == "string":
            item = {"type": ["string", "integer"]}
        prop = {"type": "array", "items": item} if _many(action) else item
    if action.help and action.help is not argparse.SUPPRESS and not isinstance(action.help, CliHelp):
        text = (action.help % {"default": action.default}
                if "%(default)" in action.help else action.help)
        clauses = _clauses(text) if action.option_strings and fixed else []
        own = next((body for verbs, body in clauses if any(w in verbs for w in fixed.values())), "")
        prop["description"] = first_sentence(own or text)
    return prop


def _required(action: argparse.Action) -> bool:
    if action.option_strings:
        return bool(action.required)
    return action.nargs not in ("?", "*")


def schema(verb: Verb) -> dict:
    """The verb's own arguments, plus `root`: the one call's working tree, which the server turns
    into the verb's `--root` and the dispatch's cwd."""
    actions = _arguments(verb)
    out = {"type": "object",
           "properties": {**{a.dest: _property(a, verb.fixed) for a in actions}, "root": server.ROOT},
           "additionalProperties": False}
    required = [a.dest for a in actions if _required(a) or a.dest == verb.source]
    if required:
        out["required"] = required
    return out


ANNOTATIONS = {
    "read": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True,
             "openWorldHint": False},
    "write": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False,
              "openWorldHint": False},
    "external": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False,
                 "openWorldHint": True},
}


def annotations(row: Row) -> dict:
    return {**ANNOTATIONS[row.cls], **({"destructiveHint": True} if row.destructive else {}),
            **({"openWorldHint": True} if row.open_world else {})}


_described: dict[str, dict] = {}


def described(rows: dict[str, Row]) -> list[dict]:
    """`tools/list`: each pillar's `build_parser()` runs once per pass, and a tool once described
    is kept for the life of the process — the parsers it reads do not change while it runs.

    A pillar whose parser does not build is left out of this pass and named on stderr, so one
    broken pillar never empties the list; the next pass tries it again."""
    parsers: dict[str, argparse.ArgumentParser | None] = {}
    for name, row in rows.items():
        if name not in _described:
            if row.pillar not in parsers:
                try:
                    parsers[row.pillar] = _pillar_parser(row.pillar)
                except Exception as exc:  # an import or build failure skips this pillar
                    parsers[row.pillar] = None
                    print(f"quenching mcp: pillar {row.pillar} skipped — {type(exc).__name__}: {exc}",
                          file=sys.stderr)
            if parsers[row.pillar] is not None:
                _described[name] = describe(name, row, parsers[row.pillar])
    return [_described[name] for name in rows if name in _described]


def mount_pillars(value: str) -> tuple[str, ...]:
    """The pillars a declared mount publishes: a name of `MOUNTS`, else the comma-separated list."""
    if value in MOUNTS:
        return MOUNTS[value]
    return tuple(part.strip() for part in value.split(",") if part.strip())


def mount_refusal(value: object) -> list[str]:
    """The pillar names a declared mount carries that the router does not have; empty when the
    mount is `all` or names only pillars this process routes."""
    if value == "all":
        return []
    if not isinstance(value, str) or not value.strip():
        return ["<empty>"]
    known = set(router().PILLARS)
    return [pillar for pillar in mount_pillars(value) if pillar not in known]


def pillar_of(name: str) -> str | None:
    """The pillar a tool name belongs to: the catalog row's, the specs adapter's, or the head of a
    published `<pillar>_<class>`."""
    row = CATALOG.get(name)
    if row is not None:
        return row.pillar
    from quenching.specs import mcp as specs_mcp
    if name in specs_mcp.COVERS:
        return "specs"
    head, _, cls = name.rpartition("_")
    pillars = {row.pillar for row in CATALOG.values()} | {"specs"}
    return head if cls in CLASSES and head in pillars else None


def available(present=None, only=None) -> dict[str, Row]:
    """The rows whose pillar is present in this process — an absent pillar publishes nothing —
    and, when `only` names pillars, no row of a pillar outside it."""
    present = present or router().present
    shown = {pillar: present(pillar) for pillar in {row.pillar for row in CATALOG.values()}}
    keep = None if only is None else set(only)
    return {name: row for name, row in CATALOG.items()
            if shown[row.pillar] and (keep is None or row.pillar in keep)}


def describe(name: str, row: Row, parser: argparse.ArgumentParser | None = None) -> dict:
    verb = resolve(row, parser)
    head = f"`cq {row.pillar} {' '.join(row.path)}`"
    accepts = schema(verb)
    required = [d for d in accepts.pop("required", []) if d not in DEFAULTS.get(name, {})]
    if required:
        accepts["required"] = required
    return {"name": name,
            "description": f"{head} — {verb.help} [class: {row.cls}]" if verb.help
            else f"{head} [class: {row.cls}]",
            "inputSchema": accepts, "annotations": annotations(row)}


def _check(action: argparse.Action, value):
    prop = _property(action)
    kind = prop["type"]
    values = value if kind == "array" else [value]
    item = prop.get("items", prop)
    if kind == "array" and (not isinstance(value, list) or not value):
        raise ToolArgs(f"`{action.dest}` must be a non-empty array")
    for one in values:
        if item["type"] == ["string", "integer"]:
            ok = (isinstance(one, int) and not isinstance(one, bool)) or (
                isinstance(one, str) and "\0" not in one and "\n" not in one)
        elif item["type"] == "boolean":
            ok = isinstance(one, bool)
        elif item["type"] == "integer":
            ok = isinstance(one, int) and not isinstance(one, bool)
        elif item["type"] == "number":
            ok = isinstance(one, (int, float)) and not isinstance(one, bool)
        else:
            # An option value may span lines (a PR body); a positional never does. NUL never.
            ok = isinstance(one, str) and "\0" not in one \
                and (bool(action.option_strings) or "\n" not in one)
        if not ok:
            raise ToolArgs(f"`{action.dest}` must be {item['type']}")
        if "enum" in item and one not in item["enum"]:
            raise ToolArgs(f"`{action.dest}` must be one of {item['enum']}")
        if not action.option_strings and isinstance(one, str) and one.startswith("-"):
            raise ToolArgs(f"`{action.dest}` cannot start with `-`")


# Bounded, so a string of thousands of digits is refused by `_check`, never `int()`'s crash.
_INTEGER_TEXT = re.compile(r"-?[0-9]{1,18}")
_NUMBER_TEXT = re.compile(r"-?[0-9]{1,18}(\.[0-9]{1,18})?")


def _coerce(action: argparse.Action, value):
    """A client that hands a numeric argument over as decimal text (`"5"`) is read as the number
    the schema declares; anything else is left for `_check` to refuse."""
    prop = _property(action)
    item = prop.get("items", prop)

    def one(text):
        if not isinstance(text, str):
            return text
        if item["type"] == "integer" and _INTEGER_TEXT.fullmatch(text):
            return int(text)
        if item["type"] == "number" and _NUMBER_TEXT.fullmatch(text):
            return float(text) if "." in text else int(text)
        return text

    if prop["type"] == "array" and isinstance(value, list):
        # an empty list would emit no flag and answer as if none was asked: the verb refuses `""`
        return [one(v) for v in value] or ([""] if action.type is comma_list else value)
    return one(value)


def _no_file(source, root: str) -> bool:
    """Whether `source` names no file: absent, `-`, or a device or pipe such as `/dev/stdin`, which
    is the server's own protocol stream. A path that does not exist is the verb's to refuse."""
    if source in (None, "", "-"):
        return True
    path = os.path.join(root, source) if isinstance(source, str) else ""
    return os.path.exists(path) and not os.path.isfile(path)


def argv(row: Row, args: dict, root: str) -> tuple[list[str], bool]:
    """`(cq argv, answers in JSON)` for one call. Raises `ToolArgs` on any argument the schema
    does not admit; nothing in `args` is passed through unchecked."""
    if not isinstance(args, dict):
        raise ToolArgs("`arguments` must be an object")
    verb = resolve(row)
    actions = {a.dest: a for a in _arguments(verb)}
    name = _logical(row)
    args = canonical(SYNONYMS.get(name, {}), args)
    for dest, value in DEFAULTS.get(name, {}).items():
        if args.get(dest) is None:
            args = {**args, dest: value}
    unknown = sorted(set(args) - set(actions))
    if unknown:
        hint = ""
        if row.path == ("leak",) and "pre_push" in unknown:
            from quenching.security import PRE_PUSH_BY_CLI   # a module a deploy may leave out
            hint = f"; {PRE_PUSH_BY_CLI}"
        free = [dest for dest in actions if dest not in args and dest not in ("spec", "root")]
        lost_spec = "spec" in actions and "spec" not in args and _required(actions["spec"])
        if (not hint and not lost_spec and len(unknown) == 1 and len(free) == 1
                and _property(actions[free[0]])["type"] != "boolean"):
            hint = f"; did you mean `{free[0]}`?"
        raise ToolArgs(f"unknown argument(s): {', '.join(unknown)}{hint}")
    if row.source and _no_file(args.get(row.source), root):
        raise ToolArgs(f"`{row.source}` is required: a tool call has no stdin, so write the text to "
                       "a regular file and pass its path")
    by_cwd = row.pillar in ROOT_BY_CWD
    head = ["--root", root] if router().PILLARS[row.pillar].takes_root and not by_cwd else []
    out = [*head, row.pillar, *row.path]
    options, positionals, skipped = [], [], None
    for dest, action in actions.items():
        if dest not in args or args[dest] is None:
            if not action.option_strings:
                if _required(action):
                    raise ToolArgs(f"`{dest}` is required")
                skipped = skipped or dest
            elif _required(action):
                raise ToolArgs(f"`{dest}` is required")
            continue
        value = _coerce(action, args[dest])
        _check(action, value)
        if _is_id(action) and isinstance(value, int):
            value = str(value)
        if not action.option_strings:
            if skipped:
                raise ToolArgs(f"`{dest}` needs `{skipped}` first")
            positionals += value if isinstance(value, list) else [value]
            continue
        flag = next(f for f in action.option_strings if f.startswith("--"))
        if isinstance(value, bool):
            if value != isinstance(action, argparse._StoreFalseAction):
                options.append(flag)
        else:
            options += [f"{flag}={one}" for one in (value if isinstance(value, list) else [value])]
    if not head and not by_cwd and _declares(verb.parser, "--root"):
        options.append(f"--root={root}")
    as_json = _declares(verb.parser, "--json")
    if as_json:
        options.append("--json")
    return out + options + positionals, as_json


def call(name: str, args: dict, root: str) -> tuple[dict, bool]:
    """`(payload, is_error)` for one catalogued tool. Raises KeyError for an unknown name."""
    row = CATALOG[name]
    try:
        if not isinstance(args, dict):
            raise ToolArgs("`arguments` must be an object")
        root = server.call_root(args, root, row.cls != "read" and row.pillar in ("git", "specs"))
        cmd, as_json = argv(row, {k: v for k, v in args.items() if k != "root"}, root)
    except ToolArgs as exc:
        return {"ok": False, "code": "mcp-bad-arguments", "message": str(exc)}, True
    held = server.CALLER_ROOT.set(args.get("root"))
    try:
        code, out, err = server.dispatch(router().main, cmd, cwd=root)
    except Exception as exc:  # a verb's crash is this call's error, never the server's exit
        return {"ok": False, "code": "mcp-core-failure",
                "message": f"{type(exc).__name__}: {exc}"}, True
    finally:
        server.CALLER_ROOT.reset(held)
    hint = "narrow the call: a smaller path, fewer sections, or a filter the verb offers"
    if not as_json:
        return server.guard({"ok": code <= 1, "exit": code, "text": (out + err).strip()},
                            hint), code > 1
    try:
        payload = json.loads(out)
    except ValueError:
        return {"ok": False, "code": "mcp-core-failure", "exit": code,
                "message": err or out.strip() or "the verb answered with no JSON"}, True
    if not isinstance(payload, dict):
        payload = {"ok": code <= 1, "result": payload}
    refused = (row.cls != "read" and payload.get("ok") is False
               and payload.get("reason") not in row.waits)
    if name in ("git_history_diff", "git_history_show"):
        payload = shorten.diff(name.removeprefix("git_"),
                               canonical(SYNONYMS.get(name, {}), args), payload, root)
    return server.guard(payload, hint), code > 1 or refused


class CatalogSurface:
    """The catalog as a surface of the common core. Tools only; resources live elsewhere."""

    name = "quenching"

    def __init__(self, present=None, only=None):
        self.present = present
        self.only = only

    def tools(self) -> dict[str, Row]:
        return available(self.present, self.only)

    def has_tool(self, name: str) -> bool:
        return name in self.tools()

    def list_tools(self) -> list[dict]:
        return described(self.tools())

    def call_tool(self, name, args, root, session):
        return call(name, args, root)

    def list_resources(self, root):
        return []

    def resource_templates(self):
        return []

    def read_resource(self, uri, root):
        raise server.ResourceError(server.NOT_FOUND, f"unknown resource: {uri}")


def surface(present=None, only=None) -> server.Composite:
    """The whole `quenching` server: the catalog, plus the specs tools when `specs` is present —
    and, when `only` names pillars, nothing outside them."""
    present = present or router().present
    keep = None if only is None else set(only)
    parts = [CatalogSurface(present, only)]
    if present("specs") and (keep is None or "specs" in keep):
        from quenching.specs import mcp as specs_mcp
        parts.append(specs_mcp.SURFACE)
    return server.Composite("quenching", parts)

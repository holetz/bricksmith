"""Catalog coverage: every `cq <pillar> <verb>` a skill, agent or reference body cites has an MCP tool.

A citation's verb path is what the pillar's own parser consumes — subparsers, and positionals whose
`choices` carry the word (`git worktree acquire`, `security leak`) — stopping at the first word that
is not a verb. A citation that ends on a group (`cq specs`, `cq git pr`) or on an unfilled
`choices` positional names no verb: it is prose, and is not counted. A covered verb is a catalog
row, a hand-written specs tool (`specs.mcp.COVERS`), or an entry of `EXCEPTIONS`, each with its
reason.
"""
from __future__ import annotations

import argparse
import importlib
import inspect
import os
import re
from typing import Iterable

from quenching.mcp import catalog

# Top-level verbs of the `cq` router that are not pillars: they pass only through EXCEPTIONS.
ROUTER_VERBS = ("deploy", "modules")

EXCEPTIONS: dict[tuple[str, ...], str] = {
    ("deploy",): "installs the surface into a target; the operator runs it",
    ("modules",): "`tools/list` already answers which pillars are present",
    ("mcp",): "the server itself",
    ("specs", "mcp"): "the specs-only mount of the server itself",
    ("specs", "serve"): "long-running project portal (an alias of `portal serve`)",
    ("portal", "serve"): "long-running project portal",
    ("specs", "migrate"): "one-time store migration the operator runs; may create remote work items",
    ("specs", "export"): "writes a directory of files outside the store, for the operator",
    ("specs", "delegate"): "creates a GitHub cloud-agent task: the human's delegation, and the "
                           "briefing is a remote write no agent grant may reach",
    ("specs", "claim", "take"): "taking a live lease is the human's call only; no agent grant may reach it",
    ("git", "worktree", "adopt"): "the SessionStart hook runs it before the MCP server is connected, "
                                  "and the orchestrator's grant is the CLI; it prepares one checkout",
    ("git", "hooks"): "writes this clone's core.hooksPath, a machine-local git setting the "
                      "operator chooses; `cq doctor` names the command",
    ("git", "worktree", "workspace"): "writes a machine-local editor file for the operator; the tasks "
                                      "seed runs it and no agent grant needs it",
    ("git", "worktree", "migrate"): "removes this machine's free sibling slots once, after the "
                                    "operator turned `location: inside` on",
}

# The bodies the coverage holds for, relative to the plugin root (`quenching/`): the references
# the bodies load cite verbs too.
SOURCES = ("skills", "agents", "references")

# A launch-time `--root <path>` may sit between the launcher and the pillar
# (`cq --root "$TARGET_ROOT" delivery status`): it is skipped, never read as the verb.
CITE = re.compile(r"\bcq(?:\.cmd)?(?:[ \t]+--root(?:=|[ \t]+)(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s`]+))?"
                  r"((?:[ \t]+[a-z][a-z0-9-]*)+)")


def _unfilled_choice(parser, filled: set) -> bool:
    return any(not a.option_strings and a.choices and a.dest not in filled
               for a in parser._actions)


def verb_path(words: list[str]) -> tuple[str, ...] | None:
    """`(pillar, *verb)` for one citation's words, or None when they name no verb."""
    if not words:
        return None
    if words[0] in ROUTER_VERBS:
        return (words[0],)
    if words[0] not in catalog.router().PILLARS:
        return None
    parser, path, filled = catalog._pillar_parser(words[0]), [words[0]], set()
    for word in words[1:]:
        subs = catalog._subparsers(parser)
        if subs is not None and word in subs.choices:
            parser = subs.choices[word]
            path.append(word)
            continue
        slot = next((a for a in parser._actions if not a.option_strings
                     and a.dest not in filled and a.choices and word in a.choices), None)
        if slot is None:
            break
        filled.add(slot.dest)
        path.append(word)
    if catalog._subparsers(parser) is not None or _unfilled_choice(parser, filled):
        return None
    return tuple(path)


def covered() -> set[tuple[str, ...]]:
    from quenching.specs import mcp as specs_mcp
    return ({(row.pillar, *row.path) for row in catalog.CATALOG.values()}
            | {("specs", *path) for path in specs_mcp.COVERS.values()}
            | set(EXCEPTIONS))


# A verb no generated grant may reach, through a tool or through the shell residue below.
DENIED = {("specs", "claim", "take")}


def _children(parser, path: tuple[str, ...]) -> list[tuple[tuple[str, ...], object]]:
    """The verb words under one parser: its subparsers, else its first `choices` positional."""
    subs = catalog._subparsers(parser)
    if subs is not None:
        return [((*path, word), sub) for word, sub in subs.choices.items()]
    slot = next((a for a in parser._actions if not a.option_strings and a.choices), None)
    return [((*path, str(word)), None) for word in slot.choices] if slot is not None else []


def _residue(path: tuple[str, ...], parser, tools: set) -> tuple[list[tuple[str, ...]], bool]:
    """`(paths, whole)`: the fewest verb paths under `path` a tool does not cover, and whether
    `path` itself is one of them — nothing below it covered nor denied, so one grant holds it."""
    if path in DENIED or path in tools:
        return [], False
    children = _children(parser, path) if parser is not None else []
    if not children:
        return [path], True
    out, whole = [], True
    for child, sub in children:
        paths, child_whole = _residue(child, sub, tools)
        out.extend(paths)
        whole = whole and child_whole
    return ([path], True) if whole else (out, False)


def cli_residue(prefix: tuple[str, ...],
                mount: frozenset[str] | None = None) -> list[tuple[str, ...]] | None:
    """The fewest verb paths under a `cq <prefix…>` grant that no MCP tool covers: the shell
    grants a narrowed deploy keeps. `EXCEPTIONS` count as uncovered, `DENIED` is never reached,
    and an empty prefix is the whole router. `None` when the prefix names no verb path, so the
    caller keeps the grant it cannot reason about. `mount` counts only the pillars the server
    publishes, so a verb whose tools the mount hides stays uncovered and keeps its shell door."""
    from quenching.specs import mcp as specs_mcp
    tools = ({(row.pillar, *row.path) for row in catalog.CATALOG.values()}
             | {("specs", *path) for path in specs_mcp.COVERS.values()})
    if mount is not None:
        tools = {tool for tool in tools if tool[0] in mount}
    if not prefix:
        out: list[tuple[str, ...]] = [(verb,) for verb in (*ROUTER_VERBS, "mcp")]
        for pillar in catalog.router().PILLARS:
            out.extend(path for path in cli_residue((pillar,), mount) or [] if path not in out)
        return out
    if prefix[0] in ROUTER_VERBS or prefix == ("mcp",):
        return [prefix]
    if prefix[0] not in catalog.router().PILLARS:
        return None
    parser, path = catalog._pillar_parser(prefix[0]), (prefix[0],)
    for word in prefix[1:]:
        child = next(((p, sub) for p, sub in _children(parser, path) if p[-1] == word), None)
        if child is None:
            return None
        path, parser = child
    # A tool on an ancestor covers everything under it.
    if any(prefix[:n] in tools for n in range(1, len(prefix))):
        return []
    return _residue(prefix, parser, tools)[0]


def uncovered(texts: Iterable[tuple[str, str]]) -> list[tuple[str, tuple[str, ...]]]:
    """`(label, verb path)` for every citation in `texts` (`(label, text)` pairs) no tool covers."""
    known, out = covered(), []
    for label, text in texts:
        for match in CITE.finditer(text):
            path = verb_path(match.group(1).split())
            if path is not None and path not in known and (label, path) not in out:
                out.append((label, path))
    return out


def bodies(plugin_root: str) -> list[tuple[str, str]]:
    """`(relative path, text)` of every markdown body under `SOURCES`."""
    out = []
    for source in SOURCES:
        for base, dirs, files in os.walk(os.path.join(plugin_root, source)):
            dirs.sort()
            for name in sorted(files):
                if name.endswith(".md"):
                    path = os.path.join(base, name)
                    with open(path, encoding="utf-8") as handle:
                        out.append((os.path.relpath(path, plugin_root), handle.read()))
    return out


# Options that name no tool parameter: the workspace is `root`, the payload is always JSON, and
# the id arrives as `spec`/`epic` under whatever name the verb spells it.
OPTION_FREE = {"json", "spec", "epic", "root"}
# A CLI option whose tool parameter is spelled differently, keyed `(pillar, *verb, option)`.
OPTION_PARAM = {
    ("specs", "show", "task"): "tasks",
    ("specs", "record", "set"): "fields",
    ("specs", "link", "add", "batch"): "members",
    **{("specs", "task", action): "action"
       for action in ("check", "uncheck", "block", "descope", "add-files")},
    ("specs", "task", "file"): "files",
}
_NO_FETCH = ("sets an environment variable of the whole process, which would outlive the call in "
             "the long-lived server")
# The CLI options no tool publishes on purpose, each with its reason. A citation of one is prose
# about the CLI; any other option of a covered verb must be a parameter of a tool that runs it.
OMITTED = {
    ("git", "commit", "renew"): "pushes the reservation to the remote from a write tool",
    ("git", "worktree", "acquire", "remote"): "a slot is cut from `origin`; another remote is the "
                                              "CLI's",
    ("git", "worktree", "release", "remote"): "a slot is given back at `origin`'s base; another "
                                              "remote is the CLI's",
    ("git", "builds", "delete"): "removes files outside the repository from a read tool",
    ("git", "preflight", "probe-claims"): "writes a ref to the remote from a read tool",
    ("security", "leak", "pre-push"): "reads the commits from stdin, which a call does not have",
    ("specs", "agent-time", "opencode-db"): "reads whatever database file the caller names",
    ("specs", "agent-time", "overwrite"): "discards recorded numbers: a person's call",
    ("specs", "artifact", "read", "out"): "writes a file from a read tool",
    ("specs", "handoff", "write", "push"): "publishes from a write tool: that is `push`",
    ("specs", "link", "add", "move"): "accepted by the CLI as a no-op",
    ("specs", "list", "full"): "the tool is lean by design",
    ("specs", "list", "lean"): "always on in the tool",
    ("specs", "list", "no-fetch"): _NO_FETCH,
    ("specs", "new", "card"): "adopts and rewrites a tracker item: a remote write from a write tool",
    ("specs", "next", "columns"): "human rendering; the tool answers JSON",
    ("specs", "next", "front"): "the default when neither `spec`, `epic` nor `milestone` is given",
    ("specs", "next", "table"): "human rendering; the tool answers JSON",
    ("specs", "promote", "force"): "archives past the open-task and merge gates: a person's call",
    ("specs", "push", "drop"): "discards unpushed writes: a person's call",
    ("specs", "record", "expect"): "the version a portal screen showed; a session has no screen",
    ("specs", "new", "check"): "the portal's dry run before a write of two captures; `create` refuses alone",
    ("specs", "section", "clear"): "lets an empty body through the guard against erasing a section",
    ("specs", "section", "fold"): "repairs a malformed spec by hand, on the CLI",
    ("specs", "status", "no-fetch"): _NO_FETCH,
}
# Options a body may not cite even as prose: each was reported as a parameter the tool refuses.
REFUSED = {("specs", "list", "no-fetch"), ("specs", "status", "no-fetch")}
# A verb of a shared parser loses every option whose help is scoped to other verbs. Where the verb
# has a function of its own, one it reads anyway still needs a parameter or a reason.
HANDLERS = {("git", "worktree", action): handler for action, handler in (
    ("acquire", "slots:acquire"), ("release", "slots:release"), ("slots", "slots:slots"),
    ("add", "worktree:_add"), ("retire", "worktree:_retire"), ("link", "worktree:_link"))}
# Verbs that share one function with their siblings, where reading it proves nothing: the help
# scope is taken as written.
SHARED = {
    ("git", "history", "show"): "`max_count` is read in the `log` branch alone",
    ("git", "history", "diff"): "`max_count` is read in the `log` branch alone",
    ("security", "audit"): "the `leak` options are read only to refuse them",
    ("security", "status"): "the `leak` options are read only to refuse them",
}
ARGS_READ = re.compile(r"""\bargs\.(\w+)|getattr\(args, ["'](\w+)["']""")
# An apostrophe after a letter, or inside `<…>`, is text (`the task's id`) and opens no string;
# a Python string prefix (`f'…'`, `rb'…'`) belongs to the quote.
QUOTED = re.compile(r""""[^"\n]*"|(?<![\w>])(?:[rR][bBfF]?|[bBfF][rR]?|[uU])?'[^'\n]*'""")
TOOL_CALL = re.compile(r"\b([a-z]+_[a-z_]+)\(([^)\n]*)\)")
OPTION = re.compile(r"(?<![\w-])--([a-z][a-z0-9-]*)")


def serving() -> dict[tuple[str, ...], list[str]]:
    """Each verb path and the logical tools that run it."""
    from quenching.specs import mcp as specs_mcp
    out: dict[tuple[str, ...], list[str]] = {}
    for name, row in catalog.CATALOG.items():
        out.setdefault((row.pillar, *row.path), []).append(name)
    for name, path in specs_mcp.COVERS.items():
        out.setdefault(("specs", *path), []).append(name)
    return out


def _tool_params() -> dict[str, set[str]]:
    from quenching.specs import mcp as specs_mcp
    tools = [*catalog.described(catalog.CATALOG), *specs_mcp.list_tools()]
    return {t["name"]: set(t["inputSchema"].get("properties", {})) for t in tools}


def _options(path: tuple[str, ...], name: str) -> dict[str, str]:
    """`{long option: dest}` of the parser behind the tool `name` at `path`."""
    row = catalog.CATALOG.get(name) or catalog.Row(path[0], path[1:], "read")
    actions = catalog.resolve(row).parser._actions
    return {flag[2:]: a.dest for a in actions for flag in a.option_strings
            if flag.startswith("--")}


def _runs(names: list[str], cited: set[str]) -> str:
    """The tool that runs a citation: the one a cited option selects, else the default."""
    from quenching.specs import mcp as specs_mcp
    selected = [n for n in names if specs_mcp.SELECTS.get(n) in cited]
    return (selected or [n for n in names if n not in specs_mcp.SELECTS] or names)[0]


def uncited_options(texts: Iterable[tuple[str, str]]) -> list[tuple[str, str, str]]:
    """`(label, tool, option)` for every option a body cites that the tool running that verb lacks:
    `cq specs show … --bogus` against `specs_show`, or `specs_read(verb="show", …, bogus=true)`
    (a grouped call is checked against its verb's schema)."""
    from quenching.mcp import grouped
    from quenching.specs import mcp as specs_mcp
    params, by_path = _tool_params(), serving()
    out: list[tuple[str, str, str]] = []

    def add(label, tool, option):
        if (label, tool, option) not in out:
            out.append((label, tool, option))

    for label, text in texts:
        for match in CITE.finditer(text):
            path = verb_path(match.group(1).split())
            names = [n for n in by_path.get(path, []) if n in params] if path else []
            if not names:
                continue
            cited = set(OPTION.findall(re.split(r"[`\n;]", text[match.start():], maxsplit=1)[0]))
            tool = _runs(names, cited)
            dests = _options(path, tool) if cited else {}
            for opt in sorted(cited):
                key = (*path, opt)
                if (opt in OPTION_FREE or (key in OMITTED and key not in REFUSED)
                        or specs_mcp.SELECTS.get(tool) == opt):
                    continue
                if OPTION_PARAM.get(key, dests.get(opt, opt.replace("-", "_"))) not in params[tool]:
                    add(label, tool, opt)
        for match in TOOL_CALL.finditer(text):
            tool, args = match.group(1), match.group(2)
            verb = re.match(r'\s*verb\s*=\s*"([\w-]+)"', args)
            if verb is not None:
                # A published `<pillar>_<class>(verb="…", …)`: check the verb's own schema.
                tool = grouped.logical(tool, verb.group(1)) or tool
                args = args[verb.end():]
            if tool in params:
                # A `=` inside a quoted value names no parameter.
                for param in re.findall(r"(\w+)\s*=", QUOTED.sub('""', args)):
                    if param not in params[tool]:
                        add(label, tool, param)
    return out


def _handler_reads(path: tuple[str, ...]) -> set[str] | None:
    """The `args.<dest>` the verb's own function reads, or None when it has none declared."""
    if path not in HANDLERS:
        return None
    module, name = HANDLERS[path].split(":")
    handler = getattr(importlib.import_module(f"quenching.git.{module}"), name)
    return {a or b for a, b in ARGS_READ.findall(inspect.getsource(handler))}


def unpublished_options() -> list[tuple[tuple[str, ...], str]]:
    """`(verb path, argument)` for every CLI argument of a covered verb that no tool running the
    verb takes and `OMITTED` does not name. A catalogued verb derives its schema from the parser,
    so only what its row hides or its option's help scopes away can be missing; a positional is
    checked against each tool, since a sibling's parameter of the same name does not serve it."""
    from quenching.specs import mcp as specs_mcp
    params, out = _tool_params(), []
    for path, names in serving().items():
        taken = set().union(*(params.get(n, set()) for n in names))
        selects = {specs_mcp.SELECTS.get(n) for n in names}
        missing: list[str] = []
        for name in names:
            row = catalog.CATALOG.get(name)
            verb = catalog.resolve(row or catalog.Row(path[0], path[1:], "read"))
            reads = _handler_reads(path)
            for action in verb.parser._actions:
                dest = action.dest
                if (isinstance(action, argparse._SubParsersAction) or dest in verb.fixed
                        or dest in catalog.SERVER_OWNED):
                    continue
                if not action.option_strings:
                    # The positional `spec_id` is the CLI's alias of `--spec`.
                    if dest == "spec_id" and catalog._declares(verb.parser, "--spec"):
                        continue
                    if (*path, dest) not in OMITTED and (
                            OPTION_PARAM.get((*path, dest), dest) not in params.get(name, set())):
                        missing.append(dest)
                    continue
                scoped = not catalog._serves(action, verb.fixed)
                if scoped and (path in SHARED or (reads is not None and dest not in reads)):
                    continue
                if row is not None and not scoped and dest not in row.hidden:
                    continue
                for flag in action.option_strings:
                    opt = flag[2:]
                    if (flag.startswith("--") and opt not in selects and (*path, opt) not in OMITTED
                            and OPTION_PARAM.get((*path, opt), dest) not in taken):
                        missing.append(opt)
        out.extend((path, opt) for opt in dict.fromkeys(missing))
    return out

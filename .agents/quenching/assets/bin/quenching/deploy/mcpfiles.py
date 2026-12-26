"""The quenching MCP entry in the harness files a target already owns, and the Python prefix it calls.

Pure: each function takes the current text (or None) and returns the new text, or None when the
file is not safe to touch. `.mcp.json`, `.codex/config.toml` and `opencode.json` belong to the user;
only the `quenching` entry is the deploy's, so every other entry survives a write and a removal.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tomllib

from quenching.common import access
from quenching.common.jsonc import jsonc_loads
from quenching.common.output import shell_line
from quenching.deploy.opencode_rules import _ACTIONS, _rules, _refusals

NAME = "quenching"
CLAUDE = ".mcp.json"
CODEX = ".codex/config.toml"
OPENCODE = "opencode.json"
FILES = (CLAUDE, CODEX, OPENCODE)
FALLBACK = ("python3",)
# The machine's own interpreter: an absolute path, read by the harness when it starts the
# `.mcp.json` server, so the tracked file stays the same on every machine.
ENV = "QUENCHING_PYTHON"
_EXPANSION = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
# The prefixes tried in order on this machine; no version is pinned, only a floor (`pyproject.toml`).
CANDIDATES = (("python3",), ("python",), ("py", "-3"))
_PROBE = "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
# Conductor → orchestrator → runner → child: the chain an orchestrated run needs in OpenCode,
# whose own default is 1.
# The native OpenCode tool that cuts a worktree outside the slot pool. No permission key refuses it
# (OpenCode v2.4.4), only the `quenching-guard` plugin does, so the deploy writes no deny; a
# `denyTools` an earlier deploy recorded is still stripped.
WORKTREE_TOOL = "worktree_create"
SUBAGENT_DEPTH = 4
_TABLE = re.compile(r"^\s*\[+\s*([^\]]*?)\s*\]+\s*(#.*)?$")
# Keys an earlier deploy wrote into the entry and this one no longer does: dropped on the next
# write. Every other key of the entry is the user's and survives (`enabled` is only defaulted).
RETIRED: dict[str, tuple[str, ...]] = {CLAUDE: (), CODEX: (), OPENCODE: ()}
_KEY = re.compile(r"""^\s*(?:"([^"]*)"|'([^']*)'|([A-Za-z0-9_-]+))\s*=""")


def _runs(prefix: tuple[str, ...]) -> bool:
    if shutil.which(prefix[0]) is None:
        return False
    try:
        done = subprocess.run([*prefix, "-c", _PROBE], capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


# One probe per prefix per deploy: `forget_probes` opens each evaluation, so a long-lived process
# (the portal) sees a PATH fixed since its last plan.
_PROBED: dict[tuple[str, ...], bool] = {}


def forget_probes() -> None:
    _PROBED.clear()


def runs_here(prefix: list[str] | tuple[str, ...]) -> bool:
    key = tuple(prefix)
    if key not in _PROBED:
        _PROBED[key] = _runs(key)
    return _PROBED[key]


def python_prefix(declared: list[str] | None, recorded: list[str] | None) -> list[str]:
    """The prefix that finds Python: the declared one, the one the last deploy recorded (so two
    machines never flap), the first that runs here, else `python3`."""
    for chosen in (declared, recorded):
        if chosen:
            return list(chosen)
    for candidate in CANDIDATES:
        if runs_here(candidate):
            return list(candidate)
    return list(FALLBACK)


def _store_alias(prefix: list[str] | tuple[str, ...]) -> bool:
    found = shutil.which(prefix[0]) if prefix else None
    return bool(found) and "windowsapps" in found.replace("\\", "/").lower().split("/")


def unrunnable_warning(prefix: list[str] | tuple[str, ...],
                       config: str = ".agents/quenching.json") -> str | None:
    """A warning when `prefix`, kept from the declaration or the last deploy, does not run here.

    The prefix stays as it is (two machines never flap); the warning names the first of
    `CANDIDATES` that runs here and the two ways out; `config` is the file the target
    is read from. A `uv`/`uvx` prefix is `direct_prefix`'s."""
    if not prefix or _through_uv(prefix) or runs_here(prefix):
        return None
    shown = shell_line(prefix)
    why = (f"`{shown}` does not run on this machine"
           + (" (it resolves to the Microsoft Store alias in WindowsApps)" if _store_alias(prefix) else ""))
    working = next((c for c in CANDIDATES if tuple(c) != tuple(prefix) and runs_here(c)), None)
    found = (f"; `{shell_line(working)}` does" if working
             else f"; none of {', '.join('`' + ' '.join(c) + '`' for c in CANDIDATES)} runs either")
    example = json.dumps(list(working)) if working else '["<path to python>"]'
    return (f"{why}{found}, so the MCP server and the hooks it calls fail to start; the deploy "
            f"keeps `{shown}` so machines do not flap: set `{ENV}` on this machine to the "
            f"absolute path of a Python that runs (the `.mcp.json` server reads it; "
            f"`.quenching/bootstrap/bootstrap.py --write` finds one and sets it), declare "
            f"`shared.mcp.command` (e.g. {example}) in the repository config "
            f"`{config}`, or put a real `{prefix[0]}` on the PATH (on Windows: turn "
            f"off its App execution alias under Settings > Apps > Advanced app settings)")


def _through_uv(prefix: list[str] | tuple[str, ...]) -> bool:
    head = re.split(r"[\\/]", prefix[0])[-1].lower() if prefix else ""
    return head.removesuffix(".exe") in {"uv", "uvx"}


def direct_prefix(prefix: list[str], recorded: list[str] | None = None) -> tuple[list[str], str | None]:
    """The prefix the hooks and the MCP server run under, and a warning when it differs.

    A hook runs on every shell call and the MCP server must answer before the harness times out,
    so neither goes through `uv`/`uvx`: `uv run` resolves the project each time and exits 2 on
    failure, which Claude Code reads as a block of the tool call.
    Such a prefix gives way to the one the last deploy recorded for the hooks, else the first of
    `CANDIDATES` that runs here, else `python3`; any other prefix is kept as it is."""
    if not _through_uv(prefix):
        return list(prefix), None
    if recorded and not _through_uv(recorded):
        chosen = list(recorded)
    else:
        chosen = next((list(c) for c in CANDIDATES if runs_here(c)), list(FALLBACK))
    return chosen, (f"`{shell_line(prefix)}` runs through uv, which resolves the project on every "
                    f"call and exits 2 on failure, blocking every shell call; the hooks and the MCP "
                    f"server run `{shell_line(chosen)}` directly")


def _load(text: str | None, section: str) -> dict | None:
    if text is None or not text.strip():
        return {}
    try:
        document = json.loads(text)
    except ValueError:
        return None
    if not isinstance(document, dict) or not isinstance(document.get(section, {}), dict):
        return None
    return document


def _dump(document: dict) -> str:
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def _object(document: dict, key: str) -> dict | None:
    """`document[key]` when it is an object or absent (created), else None: not ours to touch."""
    value = document.setdefault(key, {})
    return value if isinstance(value, dict) else None


def _depth_wanted(current, depth: int) -> bool:
    """The user's depth is missing or lower, so the deploy has to write its own."""
    return not (isinstance(current, int) and not isinstance(current, bool) and current >= depth)


_GRANTS = (("external_directory", "externalDirectory"), ("bash", "bash"))


def _held(document: dict, key: str) -> dict:
    permission = document.get("permission")
    held = permission.get(key) if isinstance(permission, dict) else None
    return held if isinstance(held, dict) else {}


def _additions(document: dict, key: str, patterns: list[str]) -> list[str]:
    """The allows the merge may write under `permission.<key>`: an absent one that no `deny` or
    `ask` read before that place also matches. A value already there is the user's."""
    earlier = _rules(document, before=key)
    held = _held(document, key)
    return [p for p in patterns if p not in held and not _refusals(earlier, key, p)]


def overridden_warnings(text: str, extras: dict) -> list[str]:
    """One line per `permission` key naming the allows of the deploy that a rule of the user's
    overrides, wholly or for some commands, and those rules."""
    try:
        document = json.loads(text)
    except ValueError:
        return []
    rules = _rules(document)
    warnings = []
    for key, name in _GRANTS:
        allows: list[str] = []
        winners: dict[str, None] = {}
        for pattern in extras.get(name) or []:
            own = (key, _ACTIONS.get(key, key), pattern, "allow")
            found = _refusals(rules[rules.index(own) + 1:] if own in rules else rules, key, pattern)
            if found:
                allows.append(f"`{pattern}`")
                winners.update(dict.fromkeys(f"`{rule[0] or rule[1]}` `{rule[2]}`: {rule[3]}"
                                             for rule in found))
        if allows:
            warnings.append(f"{OPENCODE}: your rule(s) {', '.join(winners)} prevail over the deploy's "
                            f"`{key}` allow(s) {', '.join(allows)} for the commands they match, so "
                            "those are not pre-approved")
    return warnings


def retired(recorded: dict, extras: dict) -> dict:
    """What a past deploy recorded and this one no longer wants."""
    depth = recorded.get("subagentDepth")
    out = {name: [p for p in recorded.get(name) or [] if p not in (extras.get(name) or [])]
           for _key, name in _GRANTS}
    return {"subagentDepth": depth if depth != extras.get("subagentDepth") else None,
            "denyTools": list(recorded.get("denyTools") or []), **out}


def written_extras(text: str | None, extras: dict, recorded: dict | None = None) -> dict:
    """What merging `extras` into `text` writes, plus what `recorded` already wrote that still
    holds — the only part the manifest may record, so that removal never deletes a depth or an
    allow the user already had."""
    recorded = recorded or {}
    try:
        document = json.loads(text) if text and text.strip() else {}
    except ValueError:
        document = {}
    document = document if isinstance(document, dict) else {}
    depth = extras.get("subagentDepth")
    experimental = document.get("experimental")
    current = experimental.get("subagent_depth") if isinstance(experimental, dict) else None
    permission = document.get("permission")
    perm = permission if isinstance(permission, dict) else {}
    ours = depth is not None and (_depth_wanted(current, depth)
                                  or current == depth == recorded.get("subagentDepth"))
    out = {"subagentDepth": depth if ours else None,
           "denyTools": [t for t in extras.get("denyTools") or [] if t not in perm]}
    for key, name in _GRANTS:
        patterns = extras.get(name) or []
        added = set(_additions(document, key, patterns))
        held = _held(document, key)
        out[name] = [p for p in patterns
                     if p in added or (p in (recorded.get(name) or []) and held.get(p) == "allow")]
    return out


def carries(text: str | None, recorded: dict | None) -> bool:
    """`text` already holds everything `recorded` says a deploy wrote — the depth, every pattern
    and every shell rule at `allow` — so a deploy on another machine has nothing to derive."""
    if not recorded or not text:
        return False
    try:
        document = json.loads(text)
    except ValueError:
        return False
    if not isinstance(document, dict):
        return False
    depth = recorded.get("subagentDepth")
    patterns = recorded.get("externalDirectory") or []
    rules = recorded.get("bash") or []
    denied = recorded.get("denyTools") or []
    if depth is None and not patterns and not rules and not denied:
        return False
    experimental = document.get("experimental")
    if depth is not None and not (isinstance(experimental, dict)
                                  and experimental.get("subagent_depth") == depth):
        return False
    permission = document.get("permission")
    permission = permission if isinstance(permission, dict) else {}
    if any(permission.get(tool) != "deny" for tool in denied):
        return False
    for key, wanted in (("external_directory", patterns), ("bash", rules)):
        held = permission.get(key)
        if any(not isinstance(held, dict) or held.get(item) != "allow" for item in wanted):
            return False
    return True


def _opencode_extras(document: dict, extras: dict) -> bool:
    """Write `experimental.subagent_depth` and the `external_directory` allows; False when a key
    holds a shape the merge cannot extend."""
    depth = extras.get("subagentDepth")
    if depth is not None:
        experimental = _object(document, "experimental")
        if experimental is None:
            return False
        current = experimental.get("subagent_depth")
        if _depth_wanted(current, depth):
            experimental["subagent_depth"] = depth
    denied = extras.get("denyTools") or []
    if denied or any(extras.get(name) for _key, name in _GRANTS):
        permission = _object(document, "permission")
        if permission is None:
            return False
        for tool in denied:
            if tool not in permission:
                permission[tool] = "deny"
        for key, name in _GRANTS:
            patterns = extras.get(name) or []
            if not patterns:
                continue
            added = dict.fromkeys(_additions(document, key, patterns), "allow")
            if key not in permission:
                if added:
                    # A new key goes first, so every rule the user wrote is read after it.
                    rest = dict(permission)
                    permission.clear()
                    permission.update({key: added, **rest})
                continue
            held = permission[key]
            if not isinstance(held, dict):
                return False
            if added:
                # Each rule stays where it is; a new one goes before all of them.
                rules = {**added, **held}
                held.clear()
                held.update(rules)
        _prune(document, "permission")
    return True


def _prune(document: dict, *path: str) -> None:
    """Drop the empty objects along `path`, innermost first."""
    for depth in range(len(path), 0, -1):
        parent = document
        for key in path[:depth - 1]:
            parent = parent.get(key, {})
        if isinstance(parent, dict) and parent.get(path[depth - 1]) == {}:
            del parent[path[depth - 1]]


def _opencode_strip(document: dict, extras: dict) -> None:
    """Take out what the deploy wrote: the depth while it still holds the recorded value, and the
    recorded patterns while they still say `allow`."""
    depth = extras.get("subagentDepth")
    experimental = document.get("experimental")
    if depth is not None and isinstance(experimental, dict) \
            and experimental.get("subagent_depth") == depth:
        del experimental["subagent_depth"]
        _prune(document, "experimental")
    permission = document.get("permission")
    directories = permission.get("external_directory") if isinstance(permission, dict) else None
    if isinstance(directories, dict):
        for pattern in extras.get("externalDirectory") or []:
            if directories.get(pattern) == "allow":
                del directories[pattern]
        _prune(document, "permission", "external_directory")
    if isinstance(permission, dict):
        for tool in extras.get("denyTools") or []:
            if permission.get(tool) == "deny":
                del permission[tool]
        _prune(document, "permission")
    bash = permission.get("bash") if isinstance(permission, dict) else None
    if isinstance(bash, dict):
        for pattern in extras.get("bash") or []:
            if bash.get(pattern) == "allow":
                del bash[pattern]
        _prune(document, "permission", "bash")


def _json_merge(text: str | None, section: str, entry: dict, schema: bool,
                extras: dict | None = None, rel: str = CLAUDE, defaults: tuple[str, ...] = ()) -> str | None:
    """The entry's own keys are written over the user's entry, the rest of it is kept: a key in
    `defaults` is only set when absent, so what the user turned off stays off."""
    document = _load(text, section)
    if document is None:
        return None
    if schema:
        document.setdefault("$schema", "https://opencode.ai/config.json")
    servers = document.setdefault(section, {})
    held = servers.get(NAME)
    merged_entry = held if isinstance(held, dict) else {}
    for key, value in entry.items():
        if key not in defaults or key not in merged_entry:
            merged_entry[key] = value
    for key in RETIRED.get(rel, ()):
        merged_entry.pop(key, None)
    servers[NAME] = merged_entry
    if extras and not _opencode_extras(document, extras):
        return None
    return _dump(document)


def _json_remove(text: str | None, section: str, extras: dict | None = None) -> str | None:
    """The file without the entry; `""` when nothing else is left; None when it is not safe."""
    document = _load(text, section)
    if document is None:
        return None
    servers = document.get(section, {})
    servers.pop(NAME, None)
    if not servers:
        document.pop(section, None)
    if extras:
        _opencode_strip(document, extras)
    if not set(document) - {"$schema"}:
        return ""
    return _dump(document)


def opencode_strip(text: str | None, extras: dict) -> str | None:
    """The `opencode.json` without the extras a past deploy wrote, its MCP entry kept; None when it
    is not safe to touch."""
    document = _load(text, "mcp")
    if document is None:
        return None
    _opencode_strip(document, extras)
    return _dump(document)


GLOBAL_NAMES = access.OPENCODE_GLOBAL_NAMES


def global_config_paths(env: dict) -> list[str]:
    """Where OpenCode looks for the user's config: `OPENCODE_CONFIG`, then
    `$XDG_CONFIG_HOME/opencode/` (default `~/.config/opencode/`)."""
    return access.opencode_global_paths(env)


def _global_blocks(env: dict) -> tuple[dict[str, dict], list[str]]:
    """`({path: experimental block}, unreadable paths)` across the user's config files."""
    found: dict[str, dict] = {}
    unreadable: list[str] = []
    for path in global_config_paths(env):
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as handle:
                document = jsonc_loads(handle.read())
        except (OSError, ValueError):
            unreadable.append(path)
            continue
        experimental = document.get("experimental") if isinstance(document, dict) else None
        if isinstance(experimental, dict) and experimental:
            found[path] = experimental
    return found, unreadable


def global_experimental(env: dict) -> tuple[dict[str, list[str]], list[str]]:
    """`({path: experimental keys}, unreadable paths)` across the user's config files."""
    found, unreadable = _global_blocks(env)
    return {path: sorted(block) for path, block in found.items()}, unreadable


def low_global_depths(env: dict) -> dict[str, object]:
    """The `subagent_depth` of each global `experimental` block where it is missing (None) or below
    what the deploy needs: the files the user still has to edit."""
    return {path: block.get("subagent_depth") for path, block in _global_blocks(env)[0].items()
            if _depth_wanted(block.get("subagent_depth"), SUBAGENT_DEPTH)}


def hidden_by_depth(text: str | None, env: dict) -> tuple[dict[str, list[str]], list[str]]:
    """The global `experimental` keys a project block would hide (anomalyco/opencode#60410: the
    project block replaces the global one), per file, and the global files that could not be read.
    A key the project block already carries hides nothing new, and neither does `subagent_depth`."""
    document = _load(text, "mcp") or {}
    project = document.get("experimental")
    have = set(project) if isinstance(project, dict) else set()
    found, unreadable = global_experimental(env)
    hidden = {path: [key for key in keys if key not in have and key != "subagent_depth"]
              for path, keys in found.items()}
    return {path: keys for path, keys in hidden.items() if keys}, unreadable


def _lines(text: str | None) -> list[str]:
    """The lines as TOML breaks them: `str.splitlines` would also cut a comment at U+2028 or U+0085."""
    return text.removesuffix("\n").split("\n") if text else []


def _block_ends(lines: list[str]) -> tuple[int, int] | None:
    """The span of the `[mcp_servers.quenching]` table and its subtables, if present."""
    head = f"mcp_servers.{NAME}"
    start = end = None
    for index, line in enumerate(lines):
        match = _TABLE.match(line)
        if not match:
            continue
        name = match.group(1).replace('"', "").replace("'", "").replace(" ", "")
        if name == head or name.startswith(head + "."):
            start = index if start is None else start
            end = index + 1
        elif start is not None:
            break
    if start is None:
        return None
    # The table ends at its last line of content: a comment or a blank line after it belongs to
    # whatever follows, so the merge and the removal leave it where it is.
    index = end
    while index < len(lines) and not _TABLE.match(lines[index]):
        if lines[index].strip() and not lines[index].lstrip().startswith("#"):
            end = index + 1
        index += 1
    return start, end


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _value_end(lines: list[str], index: int) -> int:
    """The line after the value that starts at `index`: a multi-line array or inline table runs
    until its brackets close (strings and comments do not count)."""
    depth = 0
    for at in range(index, len(lines)):
        quote = ""
        for char in lines[at].split("=", 1)[1] if at == index else lines[at]:
            if quote:
                quote = "" if char == quote else quote
            elif char in "\"'":
                quote = char
            elif char == "#":
                break
            elif char in "[{":
                depth += 1
            elif char in "]}":
                depth -= 1
        if depth <= 0:
            return at + 1
    return len(lines)


def _trailing_comment(line: str) -> str:
    """The comment that ends `line` with the blank run before it, or "" (a `#` inside a string is not one)."""
    quote = ""
    escaped = False
    for at, char in enumerate(line):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\" and quote == '"':
                escaped = True
            elif char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == "#":
            return line[len(line[:at].rstrip()):]
    return ""


def _entry_of(text: str) -> dict | None:
    try:
        entry = tomllib.loads(text).get("mcp_servers", {}).get(NAME)
    except tomllib.TOMLDecodeError:
        return None
    return entry if isinstance(entry, dict) else {}


def _toml_ok(text: str | None) -> bool:
    try:
        tomllib.loads(text or "")
    except tomllib.TOMLDecodeError:
        return False
    return True


def _root_header(lines: list[str], start: int, end: int) -> int | None:
    for index in range(start, end):
        match = _TABLE.match(lines[index])
        if match and not lines[index].lstrip().startswith("[["):
            if match.group(1).replace('"', "").replace("'", "").replace(" ", "") == f"mcp_servers.{NAME}":
                return index
    return None


def _write_keys(lines: list[str], header: int, stop: int, owned: dict[str, str],
                values: dict[str, object]) -> list[str]:
    """The table body `lines[header+1:stop]` with each owned key set to its wanted value, a key
    that already parses to it left as written, a retired key dropped and every other line kept."""
    body = lines[header + 1:stop]
    out: list[str] = []
    seen: set[str] = set()
    index = 0
    while index < len(body):
        match = _KEY.match(body[index])
        key = next((g for g in match.groups() if g is not None), None) if match else None
        if key not in owned and key not in RETIRED[CODEX]:
            out.append(body[index])
            index += 1
            continue
        last = _value_end(body, index)
        if key in owned and key not in seen:
            seen.add(key)
            held = _entry_of("\n".join(["[mcp_servers.quenching]", *body[index:last]])) or {}
            out.extend(body[index:last] if held.get(key) == values[key]
                       else [owned[key] + _trailing_comment(body[last - 1])])
        index = last
    missing = [owned[key] for key in owned if key not in seen]
    return [*missing, *out]


def toml_merge(text: str | None, argv: list[str]) -> str | None:
    """`text` with `command` and `args` of `[mcp_servers.quenching]` written in place, or the table
    appended; every other key, subtable, comment and server stays. None when the file does not
    parse, or when the quenching entry is spelled in a form this merge cannot edit in place."""
    if not _toml_ok(text):
        return None
    owned = {"command": f"command = {_toml_string(argv[0])}",
             "args": "args = [" + ", ".join(_toml_string(part) for part in argv[1:]) + "]"}
    values = {"command": argv[0], "args": list(argv[1:])}
    lines = _lines(text)
    span = _block_ends(lines)
    if span is None:
        kept = lines
        if kept and kept[-1].strip():
            kept = [*kept, ""]
        result = "\n".join([*kept, f"[mcp_servers.{NAME}]", *owned.values()]) + "\n"
    else:
        start, end = span
        header = _root_header(lines, start, end)
        if header is None:
            lines = [*lines[:start], f"[mcp_servers.{NAME}]", *lines[start:]]
            end += 1
            header = start
        stop = next((i for i in range(header + 1, end) if _TABLE.match(lines[i])), end)
        body = _write_keys(lines, header, stop, owned, values)
        lines = [*lines[:header + 1], *body, *lines[stop:]]
        result = "\n".join(lines) + "\n"
    entry = _entry_of(result)
    if entry is None or entry.get("command") != values["command"] or entry.get("args") != values["args"]:
        return None
    return result


def unmerged_warning(rel: str, text: str | None) -> str:
    """Why `merged` returned None for `rel`: a valid `.codex/config.toml` is only a form this merge
    cannot edit, and the table the user must edit is named; anything else is not a file it can read."""
    if rel == CODEX and _toml_ok(text):
        return (f"{rel} is valid TOML, but its {NAME} entry is an inline table or dotted keys, a form this "
                f"deploy cannot edit in place; the file was not touched — write it as a "
                f"[mcp_servers.{NAME}] table with the `command` and `args` the deploy plans")
    if rel == CODEX:
        return f"{rel} is not valid TOML; its MCP entry was not touched — fix the file and rerun the deploy"
    return (f"{rel} is not a file this deploy can merge (JSON object or valid TOML); its MCP entry was "
            "not touched — add the quenching server by hand")


def toml_remove(text: str | None) -> str | None:
    if not _toml_ok(text):
        return None
    lines = _lines(text)
    span = _block_ends(lines)
    if span is not None:
        lines = [*lines[:span[0]], *lines[span[1]:]]
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines) + "\n" if lines else ""


def claude_command(argv: list[str]) -> str:
    """The `.mcp.json` `command`: `${QUENCHING_PYTHON:-<prefix>}` when the prefix is one word, so a
    machine whose `<prefix>` does not run names its own interpreter without touching the tracked
    file — Claude Code and the Copilot CLI both expand the form in `command`. A prefix of several
    words (`py -3`) stays literal: an absolute path in the variable would not take its `-3`."""
    single = len(argv) > 1 and argv[1].endswith("/assets/bin/cq")
    return "${" + ENV + ":-" + argv[0] + "}" if single and "$" not in argv[0] else argv[0]


def expand_command(value: str, env: dict) -> str:
    """`value` with `${VAR}` and `${VAR:-default}` expanded, an unset or empty variable taking the
    default as bash's `:-` does — what a caller that starts the registered server itself needs."""
    return _EXPANSION.sub(lambda m: env.get(m.group(1)) or (m.group(2) or ""), value)


def merged(rel: str, text: str | None, argv: list[str], extras: dict | None = None) -> str | None:
    """The file with the quenching entry written, or None when it is not safe to touch. `extras`
    (`opencode.json` only) is `{subagentDepth, externalDirectory}`."""
    if rel == CODEX:
        return toml_merge(text, argv)
    if rel == OPENCODE:
        # `legacy` opens on `initialize`, which `cq mcp` serves: under `auto` OpenCode 2.2 probes
        # the 2026-07-28 revision first, and a late answer fails the connection outright.
        entry = {"type": "local", "command": list(argv), "enabled": True, "protocol": "legacy"}
        return _json_merge(text, "mcp", entry, schema=True, extras=extras, rel=rel,
                           defaults=("enabled",))
    return _json_merge(text, "mcpServers", {"type": "stdio", "command": claude_command(argv),
                                            "args": list(argv[1:])}, False, rel=rel)


def removed(rel: str, text: str | None, extras: dict | None = None) -> str | None:
    """The file without the quenching entry (and, for `opencode.json`, the recorded `extras`);
    `""` means nothing else is left."""
    if rel == CODEX:
        return toml_remove(text)
    if rel == OPENCODE:
        return _json_remove(text, "mcp", extras)
    return _json_remove(text, "mcpServers")


def harness_files(harnesses: list[str]) -> list[str]:
    wanted = {"claude": CLAUDE, "codex": CODEX, "opencode": OPENCODE}
    return [wanted[harness] for harness in harnesses if harness in wanted]

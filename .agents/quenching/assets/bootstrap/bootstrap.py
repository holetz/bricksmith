#!/usr/bin/env python3
"""Per-user setup that `cq deploy` cannot do inside the repository.

Generated into `.quenching/bootstrap/` by `cq deploy`; run it by hand. Nothing here runs on its own.

    bootstrap.py --check    read-only: report each item (default); exit 0 all done, 1 pending or
                            manual, 2 error
    bootstrap.py --write    list every write outside the repository, back up each file it changes
                            into .quenching/bootstrap/backups/<date-time>/, then apply

Idempotent: a second `--write` with everything done writes nothing. A JSON file carrying comments
is never rewritten; its item is `manual` and prints the exact snippet to paste.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

CONFIG = json.loads(r"""__CONFIG__""")

DEPTH = 4
MAX_REQUESTS = 100
# The marketplace and the plugins this repository published before it retired them: the bootstrap
# installs none of them, and `--cleanup-plugins` unregisters what is still there.
MARKETPLACE = "quenching"
RETIRED_FOR_CLAUDE = ("quenching-hud", "quenching-vitrine", "quenching-cache")
RETIRED_FOR_OPENCODE = ("integrations/opencode-vitrine", "integrations/opencode-cache",
                        "integrations/opencode-quota")
# GitHub.copilot is deprecated and folded into Copilot Chat; installing it drags an old
# copilot-chat that a VS Code shipping the chat built in refuses to downgrade to.
VSCODE_EXTENSIONS = ("GitHub.copilot-chat",)
OPENCODE_NAMES = ("opencode.json", "opencode.jsonc", "config.json")

REPO = Path(__file__).resolve().parents[2]
WINDOWS = os.name == "nt"

POSIX_LAUNCHER = """#!/bin/sh
# cq launcher installed by the quenching bootstrap: the nearest repository's own launcher wins,
# this checkout's is the fallback.
dir=$PWD
while :; do
  if [ -x "$dir/.agents/quenching/bin/cq" ]; then exec "$dir/.agents/quenching/bin/cq" "$@"; fi
  parent=$(dirname "$dir")
  [ "$parent" = "$dir" ] && break
  dir=$parent
done
exec "@REPO@/.agents/quenching/bin/cq" "$@"
"""

WINDOWS_LAUNCHER = """@echo off\r
rem cq launcher installed by the quenching bootstrap: the nearest repository's own launcher wins,\r
rem this checkout's is the fallback.\r
setlocal\r
set "dir=%CD%"\r
:up\r
if exist "%dir%\\.agents\\quenching\\bin\\cq.cmd" goto run\r
for %%I in ("%dir%\\..") do set "parent=%%~fI"\r
if /i "%parent%"=="%dir%" goto fallback\r
set "dir=%parent%"\r
goto up\r
:fallback\r
set "dir=@REPO@"\r
:run\r
endlocal & "%dir%\\.agents\\quenching\\bin\\cq.cmd" %*\r
"""


def home() -> Path:
    return Path(os.path.expanduser("~"))


def launcher_path() -> Path:
    return home() / ".local" / "bin" / ("cq.cmd" if WINDOWS else "cq")


def launcher_text() -> str:
    return (WINDOWS_LAUNCHER if WINDOWS else POSIX_LAUNCHER).replace("@REPO@", str(REPO))


def jsonc_loads(text: str):
    """JSON with `//` and `/* */` comments and trailing commas."""
    out, index, size = [], 0, len(text)
    while index < size:
        char = text[index]
        if char == '"':
            end = index + 1
            while end < size and text[end] != '"':
                end += 2 if text[end] == "\\" else 1
            out.append(text[index:end + 1])
            index = end + 1
        elif text.startswith("//", index):
            newline = text.find("\n", index)
            index = size if newline < 0 else newline
        elif text.startswith("/*", index):
            close = text.find("*/", index + 2)
            index = size if close < 0 else close + 2
        else:
            out.append(char)
            index += 1
    return json.loads(re.sub(r",(\s*[}\]])", r"\1", "".join(out)))


def read_document(path: Path):
    """`(document, strict, error)`: `strict` is False when only the comment-tolerant read worked."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return None, False, str(exc)
    try:
        return json.loads(text), True, None
    except ValueError:
        pass
    try:
        return jsonc_loads(text), False, None
    except ValueError as exc:
        return None, False, f"not JSON: {exc}"


def dump(document) -> str:
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


# __KEEP__


def write_document(path: Path, document) -> None:
    """`document` written to `path`; a file already there keeps every line that did not change."""
    text = dump(document)
    if path.is_file():
        text = keep_json(path.read_bytes().decode("utf-8"), text)  # noqa: F821 - embedded above by the deploy
    path.write_bytes(text.encode("utf-8"))


def action(item: str, state: str, detail: str, writes=(), apply=None, snippet: str | None = None) -> dict:
    return {"item": item, "state": state, "detail": detail, "writes": [str(w) for w in writes],
            "apply": apply, "snippet": snippet}


# ---- launcher -------------------------------------------------------------------------------

def path_entries(value: str) -> list[str]:
    return [part for part in value.split(os.pathsep) if part]


def with_path_entry(value: str, entry: str) -> str:
    """`value` with `entry` appended unless it is already a (case-folded, slash-folded) member."""
    def fold(part: str) -> str:
        return part.replace("/", "\\").rstrip("\\").lower()

    if any(fold(part) == fold(entry) for part in path_entries(value)):
        return value
    return os.pathsep.join([*path_entries(value), entry])


def _write_launcher() -> None:
    target = launcher_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(launcher_text().encode("utf-8"))
    if not WINDOWS:
        os.chmod(target, 0o755)


def _user_path():
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0,
                        winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        try:
            value, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            value, kind = "", winreg.REG_EXPAND_SZ
    return value, kind


def _set_user_path(entry: str, backup: Path) -> None:
    import winreg
    value, kind = _user_path()
    backup.mkdir(parents=True, exist_ok=True)
    (backup / "user-path.txt").write_text(value, encoding="utf-8")
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "Path", 0, kind, with_path_entry(value, entry))


def plan_launcher(backup: Path) -> list[dict]:
    target = launcher_path()
    current = target.read_bytes().decode("utf-8", "replace") if target.is_file() else None
    executable = WINDOWS or (target.is_file() and os.access(target, os.X_OK))
    if current == launcher_text() and executable:
        out = [action("launcher", "ok", f"{target} is current")]
    else:
        what = "create" if current is None else "replace (backed up)"
        out = [action("launcher", "todo", f"{what} {target}", [target], _write_launcher)]
    directory = str(target.parent)
    if WINDOWS:
        value, _kind = _user_path()
        if with_path_entry(value, directory) == value:
            out.append(action("launcher-path", "ok", f"{directory} is on the user PATH"))
        else:
            out.append(action("launcher-path", "todo",
                              f"append {directory} to the user PATH (HKCU\\Environment\\Path; the old "
                              f"value is saved to {backup / 'user-path.txt'})",
                              ["HKCU\\Environment\\Path"], lambda: _set_user_path(directory, backup)))
    elif directory in path_entries(os.environ.get("PATH", "")):
        out.append(action("launcher-path", "ok", f"{directory} is on PATH"))
    else:
        out.append(action("launcher-path", "manual", f"{directory} is not on PATH; this script edits "
                          "no shell profile",
                          snippet=f'export PATH="{directory}:$PATH"   # in your shell profile'))
    return out


# ---- Python for the MCP server ----------------------------------------------------------------

PYTHON_ENV = "QUENCHING_PYTHON"
_PROBE = "import sys; print(sys.executable) if sys.version_info >= (3, 11) else sys.exit(1)"
_DEFAULT = re.compile(r"^\$\{" + PYTHON_ENV + r":-(.*)\}$")


def _which(name: str) -> str | None:
    return shutil.which(name)


def _run(argv: list[str]) -> str | None:
    """The stripped stdout of `argv`, or None when it does not start or exits non-zero."""
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def store_alias(path: str | None) -> bool:
    """`path` is the Microsoft Store alias under WindowsApps, which never runs a real Python."""
    return bool(path) and "windowsapps" in path.replace("\\", "/").lower().split("/")


def python_runs(argv: list[str]) -> str | None:
    """The real interpreter behind `argv` when it runs a Python 3.11 or later; never the alias."""
    found = argv[0] if re.search(r"[\\/]", argv[0]) else _which(argv[0])  # a path, else a name
    if not found or store_alias(found):
        return None
    executable = _run([*argv, "-c", _PROBE])
    return executable if executable and not store_alias(executable) else None


def find_python() -> str | None:
    """The absolute path of a Python that really runs here: what `uv python find` returns, then
    `py -3`, then `python`, then `python3` — never the WindowsApps alias."""
    if _which("uv"):
        found = _run(["uv", "python", "find"])
        real = python_runs([found]) if found else None
        if real:
            return real
    for argv in (["py", "-3"], ["python"], ["python3"]):
        found = python_runs(argv)
        if found:
            return found
    return None


def registered_prefix() -> tuple[list[str], bool]:
    """`(prefix, reads_variable)`: the interpreter argv the repository's `.mcp.json` starts the
    server with, and whether its `command` is `${QUENCHING_PYTHON:-<prefix>}`. A literal command
    (`py -3`, which the deploy never wraps) is `command` plus the `args` before the `cq` path, and
    the variable changes nothing there. No registered entry reads as the deploy's own default."""
    document, _strict, _error = read_document(REPO / ".mcp.json")
    servers = document.get("mcpServers") if isinstance(document, dict) else None
    entry = servers.get("quenching") if isinstance(servers, dict) else None
    command = entry.get("command") if isinstance(entry, dict) else None
    if not isinstance(command, str) or not command.strip():
        return ["python3"], True
    match = _DEFAULT.match(command)
    if match:
        return [match.group(1)], True
    args = entry.get("args") if isinstance(entry.get("args"), list) else []
    prefix = [command]
    for arg in args:
        if not isinstance(arg, str) or arg.replace("\\", "/").endswith("assets/bin/cq"):
            break
        prefix.append(arg)
    return prefix, False


def _user_variable() -> str | None:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ) as key:
        try:
            return winreg.QueryValueEx(key, PYTHON_ENV)[0]
        except FileNotFoundError:
            return None


def _set_user_variable(value: str) -> None:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, PYTHON_ENV, 0, winreg.REG_SZ, value)
    try:  # new processes started from Explorer read the change without a new sign-in
        import ctypes
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000,
                                                 None)
    except (OSError, AttributeError):
        pass


def plan_python() -> list[dict]:
    """`QUENCHING_PYTHON`, the interpreter the `.mcp.json` server starts on this machine: needed
    only where the registered prefix does not run (on Windows, `python3` is often the Store alias
    or uv's extensionless script); `--write` sets it on Windows, elsewhere the line is printed."""
    prefix, reads_variable = registered_prefix()
    shown = " ".join(prefix)
    if not reads_variable:
        ignored = (f"the registered `.mcp.json` names `{shown}` literally and does not read "
                   f"{PYTHON_ENV}, so this script neither proposes nor sets it")
        if python_runs(prefix):
            return [action("python", "ok", f"`{shown}` runs; {ignored}")]
        config = next((name for name in (".claude/quenching.json", ".agents/quenching.json")
                       if (REPO / name).is_file()), ".agents/quenching.json")
        return [action("python", "manual", f"`{shown}` does not run here (the MCP server fails to "
                       f"start); {ignored}: declare a one-word `shared.mcp.command` in "
                       f"`{config}` and redeploy, or install a Python that "
                       f"`{shown}` reaches")]
    current = _user_variable() if WINDOWS else None
    current = current if current is not None else os.environ.get(PYTHON_ENV)
    if current is not None and current.strip() and python_runs([current]):
        return [action("python", "ok", f"{PYTHON_ENV}={current} runs")]
    if current is None and python_runs(prefix):
        return [action("python", "ok", f"`{shown}` runs; {PYTHON_ENV} is not needed")]
    why = (f"{PYTHON_ENV} is set but empty" if current is not None and not current.strip()
           else f"{PYTHON_ENV}={current} does not run a Python 3.11 or later" if current is not None
           else f"`{shown}` does not run here (the MCP server fails to start)")
    found = find_python()
    if not found:
        return [action("python", "manual", f"{why}; no Python 3.11 or later was found (tried "
                       "`uv python find`, `py -3`, `python`, `python3`): install one, then rerun")]
    if WINDOWS:
        return [action("python", "todo", f"{why}; set {PYTHON_ENV}={found} for this user "
                       f"(HKCU\\Environment\\{PYTHON_ENV}); open a new session to see it",
                       [f"HKCU\\Environment\\{PYTHON_ENV}"], lambda: _set_user_variable(found))]
    return [action("python", "manual", f"{why}; {found} runs: this script edits no shell profile",
                   snippet=f'export {PYTHON_ENV}="{found}"   # in your shell profile')]


# ---- OpenCode -------------------------------------------------------------------------------

def opencode_files() -> list[Path]:
    """The user's OpenCode config files that exist, as OpenCode reads them."""
    paths = [Path(os.environ["OPENCODE_CONFIG"])] if os.environ.get("OPENCODE_CONFIG") else []
    base = os.environ.get("XDG_CONFIG_HOME") or str(home() / ".config")
    paths += [Path(base) / "opencode" / name for name in OPENCODE_NAMES]
    return [path for path in dict.fromkeys(paths) if path.is_file()]


def _edit_json(path: Path, mutate) -> None:
    document, _strict, _error = read_document(path)
    mutate(document)
    write_document(path, document)


def plan_opencode_depth() -> list[dict]:
    out = []
    for path in opencode_files():
        document, strict, error = read_document(path)
        if error or not isinstance(document, dict):
            out.append(action("opencode-depth", "manual", f"{path} could not be read ({error})"))
            continue
        block = document.get("experimental")
        if not isinstance(block, dict) or not block:
            continue  # no global block to hide: the deploy writes the depth into the project file
        if isinstance(block.get("subagent_depth"), int) and block["subagent_depth"] >= DEPTH:
            out.append(action("opencode-depth", "ok", f"{path} sets experimental.subagent_depth"))
        elif not strict:
            out.append(action("opencode-depth", "manual",
                              f"{path} carries comments, so it is not rewritten",
                              snippet=f'add to its "experimental" block:  "subagent_depth": {DEPTH}'))
        else:
            out.append(action("opencode-depth", "todo",
                              f"set experimental.subagent_depth to {DEPTH} in {path} (a project "
                              "`experimental` block replaces this one, so the depth lives here)",
                              [path], lambda p=path: _edit_json(
                                  p, lambda d: d["experimental"].update(subagent_depth=DEPTH))))
    return out or [action("opencode-depth", "ok", "no global `experimental` block; the project file "
                          "carries the depth")]


def retired_opencode_entries(document: dict) -> list[str]:
    """The `plugins` entries of an OpenCode config that name a retired plugin, by path suffix."""
    plugins = document.get("plugins")
    if not isinstance(plugins, list):
        return []
    return [entry for entry in plugins if isinstance(entry, str)
            and entry.replace("\\", "/").rstrip("/").endswith(RETIRED_FOR_OPENCODE)]


def plan_opencode_cleanup() -> list[dict]:
    out = []
    for path in opencode_files():
        document, strict, error = read_document(path)
        if error or not isinstance(document, dict):
            out.append(action("opencode-cleanup", "manual", f"{path} could not be read ({error})"))
            continue
        retired = retired_opencode_entries(document)
        if not retired:
            continue
        if not strict:
            out.append(action("opencode-cleanup", "manual", f"{path} carries comments, so it is not rewritten",
                              snippet="remove from its \"plugins\" array:  " + ", ".join(f'"{e}"' for e in retired)))
            continue

        def apply(p=path) -> None:
            def mutate(doc: dict) -> None:
                gone = retired_opencode_entries(doc)
                doc["plugins"] = [e for e in doc["plugins"] if e not in gone]
            _edit_json(p, mutate)
        out.append(action("opencode-cleanup", "todo", f"unlist {', '.join(retired)} from {path}", [path], apply))
    return out


# ---- access to the slots and the sibling stores ---------------------------------------------
# The family names this machine's checkout, so its grants live in this user's files and never in
# a versioned one. `family_patterns` and `family_rules` are copies of `access.patterns` and
# `access.family_rules`; a conformance test ties them together.

FILE_TOOLS = ("Read", "Edit", "Write")


def primary_checkout() -> str | None:
    """The primary checkout of this repository, from the git common dir (a slot resolves to it)."""
    common = _run(["git", "-C", str(REPO), "rev-parse", "--path-format=absolute", "--git-common-dir"])
    if not common:
        return None
    common = os.path.normpath(common)
    return os.path.dirname(common) if os.path.basename(common) == ".git" else None


def family_patterns(primary: str, home_dir: str | None) -> list[str]:
    """The slots (beside the primary or in its `.worktrees/`) and the store (`<primary>.*`), `~/` under the home."""
    path = os.path.abspath(primary).replace(os.sep, "/")
    parent, name = path.rsplit("/", 1)
    found = [f"{parent}/{name}-slot-*", f"{path}/.worktrees/{name}-slot-*", f"{path}.*"]
    if home_dir:
        home_dir = os.path.normpath(home_dir).replace(os.sep, "/").rstrip("/")
        found = ["~" + item[len(home_dir):] if item.startswith(home_dir + "/") else item
                 for item in found]
    return found


def family_rules(primary: str, home_dir: str | None) -> list[str]:
    """The Claude Code `Read/Edit/Write` rules for the family: `~/` stays, absolute takes `//`."""
    return [f"{tool}({pattern if pattern.startswith('~/') else '//' + pattern.lstrip('/')}/**)"
            for pattern in family_patterns(primary, home_dir) for tool in FILE_TOOLS]


def _no_family(item: str) -> list[dict]:
    return [action(item, "n/a", f"{REPO} is not a git checkout: no slot or store to grant")]


def _write_new(path: Path, document) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_document(path, document)


def plan_claude_access() -> list[dict]:
    """The family's `permissions.allow` rules in the user's Claude Code settings."""
    primary = primary_checkout()
    if primary is None:
        return _no_family("claude-access")
    wanted = family_rules(primary, str(home()))
    target = claude_dir() / "settings.json"
    document, strict, error = read_document(target) if target.is_file() else ({}, True, None)
    snippet = 'add to its "permissions"."allow" list:  ' + ", ".join(json.dumps(r) for r in wanted)
    if error or not isinstance(document, dict):
        return [action("claude-access", "manual", f"{target} could not be read ({error})",
                       snippet=snippet)]
    permissions = document.get("permissions", {})
    allow = permissions.get("allow", []) if isinstance(permissions, dict) else None
    if not isinstance(allow, list):
        return [action("claude-access", "manual", f"{target} has a `permissions.allow` that is not "
                       "a list, so it is not rewritten", snippet=snippet)]
    missing = [rule for rule in wanted if rule not in allow]
    if not missing:
        return [action("claude-access", "ok", f"{target} allows the slots and the stores")]
    if not strict:
        return [action("claude-access", "manual", f"{target} carries comments, so it is not rewritten",
                       snippet=snippet)]

    def apply() -> None:
        doc = read_document(target)[0] if target.is_file() else {}
        rules = doc.setdefault("permissions", {}).setdefault("allow", [])
        rules.extend(rule for rule in wanted if rule not in rules)
        _write_new(target, doc)
    return [action("claude-access", "todo", f"allow the slots and the stores in {target}: "
                   + ", ".join(missing), [target], apply)]


def _opencode_allowed(document: dict) -> list[str]:
    """The `external_directory` resources a config allows, V1 object and V2 rule list alike."""
    found = []
    permission = document.get("permission")
    directories = permission.get("external_directory") if isinstance(permission, dict) else None
    if isinstance(directories, dict):
        found += [key for key, value in directories.items() if value == "allow"]
    rules = document.get("permissions")
    if isinstance(rules, list):
        found += [rule.get("resource") for rule in rules if isinstance(rule, dict)
                  and rule.get("action") == "external_directory" and rule.get("effect") == "allow"]
    return found


def _allow_directories(document: dict, patterns: list[str]) -> None:
    """Add the patterns in the form the file already uses: the V2 `permissions` rule list when it
    has one, else the V1 `permission.external_directory` object (OpenCode reads both)."""
    rules = document.get("permissions")
    if isinstance(rules, list):
        rules.extend({"action": "external_directory", "resource": pattern, "effect": "allow"}
                     for pattern in patterns)
        return
    directories = document.setdefault("permission", {}).setdefault("external_directory", {})
    for pattern in patterns:
        directories[pattern] = "allow"


def _extendable(document: dict) -> bool:
    """`_allow_directories` can extend this config without guessing at a shape it does not know."""
    if "permissions" in document:
        return isinstance(document["permissions"], list)
    permission = document.get("permission")
    if permission is None:
        return True
    return isinstance(permission, dict) and isinstance(permission.get("external_directory", {}), dict)


def plan_opencode_access() -> list[dict]:
    """The family's `external_directory` allows in the user's global OpenCode config."""
    primary = primary_checkout()
    if primary is None:
        return _no_family("opencode-access")
    wanted = family_patterns(primary, str(home()))
    existing = opencode_files()
    held: list[str] = []
    for path in existing:
        document = read_document(path)[0]
        if isinstance(document, dict):
            held += _opencode_allowed(document)
    missing = [pattern for pattern in wanted if pattern not in held]
    target = existing[0] if existing else Path(
        os.environ.get("XDG_CONFIG_HOME") or str(home() / ".config")) / "opencode" / "opencode.json"
    if not missing:
        return [action("opencode-access", "ok", f"{target} allows the slots and the stores")]
    document, strict, error = read_document(target) if target.is_file() else ({}, True, None)
    snippet = 'add to its "permissions" list:  ' + ", ".join(json.dumps(
        {"action": "external_directory", "resource": p, "effect": "allow"}) for p in missing)
    if error or not isinstance(document, dict):
        return [action("opencode-access", "manual", f"{target} could not be read ({error})",
                       snippet=snippet)]
    if not _extendable(document):
        return [action("opencode-access", "manual", f"{target} holds a permission shape this script "
                       "does not extend, so it is not rewritten", snippet=snippet)]
    if not strict:
        return [action("opencode-access", "manual", f"{target} carries comments, so it is not rewritten",
                       snippet=snippet)]

    def apply() -> None:
        doc = read_document(target)[0] if target.is_file() else {}
        _allow_directories(doc, [p for p in missing if p not in _opencode_allowed(doc)])
        _write_new(target, doc)
    return [action("opencode-access", "todo", f"allow the slots and the stores in {target}: "
                   + ", ".join(missing), [target], apply)]


# ---- Claude Code ----------------------------------------------------------------------------

def claude_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or home() / ".claude")


def claude_installed() -> tuple[set[str], set[str]]:
    """`(installed plugin ids, known marketplace names)`, read from Claude Code's own files."""
    plugins, markets = set(), set()
    document = read_document(claude_dir() / "plugins" / "installed_plugins.json")[0]
    if isinstance(document, dict) and isinstance(document.get("plugins"), dict):
        plugins = set(document["plugins"])
    document = read_document(claude_dir() / "plugins" / "known_marketplaces.json")[0]
    if isinstance(document, dict):
        markets = set(document)
    return plugins, markets


def run_all(commands: list[list[str]]) -> None:
    for command in commands:
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if done.returncode != 0:
            raise RuntimeError(f"`{' '.join(command)}` exited {done.returncode}: "
                               f"{(done.stderr or done.stdout).strip()[-300:]}")


def retired_claude_plugins() -> list[str]:
    plugins, _markets = claude_installed()
    return [f"{name}@{MARKETPLACE}" for name in RETIRED_FOR_CLAUDE if f"{name}@{MARKETPLACE}" in plugins]


def plan_claude_cleanup() -> list[dict]:
    commands = [["claude", "plugin", "uninstall", plugin_id, "--scope", "user"]
                for plugin_id in retired_claude_plugins()]
    if not commands:
        return []
    text = "; ".join(" ".join(c) for c in commands)
    if shutil.which("claude") is None:
        return [action("claude-cleanup", "manual", "`claude` is not on PATH; run: " + text)]
    root = claude_dir()
    writes = [root / "plugins" / "installed_plugins.json", root / "settings.json"]
    return [action("claude-cleanup", "todo", "run: " + text, writes, lambda: run_all(commands))]


# ---- VS Code --------------------------------------------------------------------------------

def vscode_settings() -> Path:
    if WINDOWS:
        return Path(os.environ.get("APPDATA") or home() / "AppData" / "Roaming") / "Code" / "User" / "settings.json"
    if sys.platform == "darwin":
        return home() / "Library" / "Application Support" / "Code" / "User" / "settings.json"
    return Path(os.environ.get("XDG_CONFIG_HOME") or home() / ".config") / "Code" / "User" / "settings.json"


def vscode_builtin(code: str) -> set[str]:
    """The `publisher.name` ids VS Code ships inside its install, which `--list-extensions` omits.

    `code` sits in `<install>/bin/` (Windows, Linux) or `Resources/app/bin/` (macOS); the newer
    Windows installer nests the app under a commit-named folder. No version is read or pinned."""
    install = Path(code).resolve().parent.parent
    found = set()
    for pattern in ("resources/app/extensions/*/package.json", "*/resources/app/extensions/*/package.json",
                    "extensions/*/package.json"):
        for manifest in install.glob(pattern):
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and data.get("publisher") and data.get("name"):
                found.add(f"{data['publisher']}.{data['name']}".lower())
    return found


# this run's refused installs, by lowercased id: "built-in" when VS Code already ships the
# extension (the message may be localized, so this is the fallback to `vscode_builtin`), else the
# reason; the re-plan after `--write` reads it so an optional extension never fails the bootstrap
VSCODE_REFUSED: dict[str, str] = {}


def install_extensions(code: str, names: list[str]) -> None:
    for name in names:
        done = subprocess.run([code, "--install-extension", name], capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
        if done.returncode != 0:
            text = f"{done.stdout}\n{done.stderr}"
            VSCODE_REFUSED[name.lower()] = ("built-in" if "built-in extension" in text
                                            else f"exited {done.returncode}: {text.strip()[-300:]}")


def plan_vscode() -> list[dict]:
    out = []
    target = vscode_settings()
    if target.is_file():
        document, strict, error = read_document(target)
    else:
        document, strict, error = {}, True, None
    value = document.get("chat.agent.maxRequests") if isinstance(document, dict) else None
    snippet = f'"chat.agent.maxRequests": {MAX_REQUESTS}'
    if error or not isinstance(document, dict):
        out.append(action("vscode-settings", "manual", f"{target} could not be read ({error})", snippet=snippet))
    elif isinstance(value, int) and value >= MAX_REQUESTS:
        out.append(action("vscode-settings", "ok", f"{target} sets chat.agent.maxRequests"))
    elif not strict:
        out.append(action("vscode-settings", "manual", f"{target} carries comments, so it is not rewritten",
                          snippet=snippet))
    else:
        def apply() -> None:
            doc = read_document(target)[0] if target.is_file() else {}
            doc["chat.agent.maxRequests"] = MAX_REQUESTS
            target.parent.mkdir(parents=True, exist_ok=True)
            write_document(target, doc)
        out.append(action("vscode-settings", "todo", f"set chat.agent.maxRequests to {MAX_REQUESTS} in {target}",
                          [target], apply))
    code = shutil.which("code")
    if code is None:
        out.append(action("vscode-extensions", "manual", "`code` is not on PATH; install: "
                          + ", ".join(VSCODE_EXTENSIONS)))
        return out
    done = subprocess.run([code, "--list-extensions"], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    have = {line.strip().lower() for line in done.stdout.splitlines()} | vscode_builtin(code)
    have |= {name for name, why in VSCODE_REFUSED.items() if why == "built-in"}
    missing = [name for name in VSCODE_EXTENSIONS if name.lower() not in have]
    failed = [name for name in missing if name.lower() in VSCODE_REFUSED]
    run = "; ".join(f"code --install-extension {n}" for n in missing)
    if done.returncode != 0:
        out.append(action("vscode-extensions", "manual", "`code --list-extensions` failed"))
    elif not missing:
        out.append(action("vscode-extensions", "ok", "the extensions are installed"))
    elif failed:
        reasons = "; ".join(f"{n} {VSCODE_REFUSED[n.lower()]}" for n in failed)
        out.append(action("vscode-extensions", "manual", f"the install failed ({reasons}); run: {run}"))
    else:
        out.append(action("vscode-extensions", "todo", "run: " + run, [],
                          lambda: install_extensions(code, missing)))
    return out


# ---- driver ---------------------------------------------------------------------------------

def retired_plugins_found() -> bool:
    """Whether a retired plugin is still registered, for the hint a run without the flag prints."""
    harnesses = CONFIG.get("harnesses", [])
    if "claude" in harnesses and retired_claude_plugins():
        return True
    if "opencode" in harnesses:
        documents = [read_document(path)[0] for path in opencode_files()]
        return any(retired_opencode_entries(d) for d in documents if isinstance(d, dict))
    return False


def build_plan(backup: Path, cleanup: bool = False) -> list[dict]:
    harnesses = CONFIG.get("harnesses", [])
    out = plan_launcher(backup)
    if "claude" in harnesses:
        out += plan_python() + plan_claude_access()
    if "opencode" in harnesses:
        out += plan_opencode_depth() + plan_opencode_access()
        if cleanup:
            out += plan_opencode_cleanup()
    if "claude" in harnesses and cleanup:
        out += plan_claude_cleanup()
    if CONFIG.get("vscode"):
        out += plan_vscode()
    return out


def back_up(path: str, backup: Path) -> str | None:
    source = Path(path)
    if not source.is_file():
        return None
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(source).lstrip("/\\"))
    backup.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, backup / name)
    return str(backup / name)


def report(actions: list[dict]) -> None:
    for item in actions:
        print(f"  {item['state']:<6} {item['item']}: {item['detail']}")
        if item["snippet"]:
            print(f"         paste: {item['snippet']}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="bootstrap", description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="read-only report (default)")
    mode.add_argument("--write", action="store_true", help="list, back up and apply")
    parser.add_argument("--cleanup-plugins", action="store_true",
                        help="also unregister the retired quenching plugins (opt-in)")
    args = parser.parse_args(argv)
    stamp = time.strftime("%Y%m%dT%H%M%S")
    backup = REPO / ".quenching" / "bootstrap" / "backups" / stamp
    try:
        actions = build_plan(backup, args.cleanup_plugins)
    except OSError as exc:
        print(f"bootstrap: {exc}", file=sys.stderr)
        return 2
    print(f"quenching bootstrap {CONFIG.get('version', '')} — {REPO}")
    report(actions)
    if not args.cleanup_plugins and retired_plugins_found():
        print("  optional: unregister the retired quenching plugins; rerun with --cleanup-plugins")
    todo = [a for a in actions if a["state"] == "todo"]
    if not args.write:
        return 1 if any(a["state"] in ("todo", "manual") for a in actions) else 0
    if not todo:
        print("nothing to write")
        return 1 if any(a["state"] == "manual" for a in actions) else 0
    print("\nabout to write outside the repository:")
    for item in todo:
        for path in item["writes"] or ["(runs a command; no file of its own)"]:
            print(f"  {item['item']}: {path}")
    print(f"backups go to {backup}\n")
    # every path is backed up once, before any apply: a second item on the same file would
    # otherwise copy the already-edited file over the original
    backed_up = set()
    for item in todo:
        for path in item["writes"]:
            if str(Path(path)) in backed_up:
                continue
            backed_up.add(str(Path(path)))
            saved = back_up(path, backup)
            if saved:
                print(f"  backed up {path} -> {saved}")
    failed = False
    for item in todo:
        try:
            item["apply"]()
            print(f"  done   {item['item']}")
        except (OSError, RuntimeError, ValueError) as exc:
            failed = True
            print(f"  failed {item['item']}: {exc}", file=sys.stderr)
    if failed:
        return 2
    remaining = [a for a in build_plan(backup, args.cleanup_plugins) if a["state"] in ("todo", "manual")]
    return 1 if remaining else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

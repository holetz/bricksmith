#!/usr/bin/env python3
"""Per-user setup that `cq deploy` cannot do inside the repository.

Generated into `.quenching/bootstrap/` by `cq deploy`; run it by hand. Nothing here runs on its own.

    bootstrap.py --check    read-only: report each item (default); exit 0 all done, 1 pending or
                            manual, 2 error
    bootstrap.py --write    list every write outside the repository, back up each file it changes
                            into .quenching/bootstrap/backups/<date-time>/, then apply
    --desktop               opt in to the quenching desktop app: download the installer of this
                            deploy's version from its GitHub release, check its SHA-256, install
                            it per user (Windows: NSIS; Linux: an AppImage in ~/.local/bin)

Idempotent: a second `--write` with everything done writes nothing. A JSON file carrying comments
is never rewritten; its item is `manual` and prints the exact snippet to paste.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

CONFIG = json.loads(r"""__CONFIG__""")

DEPTH = 4
MAX_REQUESTS = 100
MARKETPLACE = "quenching"
MARKETPLACE_SOURCE = "holetz/quenching"
CLAUDE_PLUGINS = ("quenching-hud", "quenching-cache")
# GitHub.copilot is deprecated and folded into Copilot Chat; installing it drags an old
# copilot-chat that a VS Code shipping the chat built in refuses to downgrade to.
VSCODE_EXTENSIONS = ("GitHub.copilot-chat",)
OPENCODE_NAMES = ("opencode.json", "opencode.jsonc", "config.json")
VITRINE = "integrations/opencode-vitrine"
DESKTOP_RELEASES = "https://github.com/holetz/quenching/releases/download"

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
        return [action("python", "manual", f"`{shown}` does not run here (the MCP server fails to "
                       f"start); {ignored}: declare a one-word `shared.mcp.command` in "
                       "`.agents/quenching.json` and redeploy, or install a Python that "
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
    path.write_text(dump(document), encoding="utf-8", newline="\n")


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


def vitrine_dir(checkout: str | None) -> Path | None:
    for base in (checkout, os.environ.get("QUENCHING_CHECKOUT"), str(REPO)):
        if base and (Path(base) / VITRINE / "package.json").is_file():
            return Path(base) / VITRINE
    return None


def plan_opencode_plugin(checkout: str | None) -> list[dict]:
    package = vitrine_dir(checkout)
    if package is None:
        return [action("opencode-plugin", "manual", "no quenching checkout with "
                       f"{VITRINE}; rerun with --quenching-checkout <path>")]
    if not (package / "dist").is_dir():
        return [action("opencode-plugin", "manual", f"{package} has no dist/; build it first",
                       snippet=f"cd {package} && npm ci && npm run build")]
    entry = str(package)
    existing = opencode_files()
    target = existing[0] if existing else Path(
        os.environ.get("XDG_CONFIG_HOME") or str(home() / ".config")) / "opencode" / "opencode.json"
    document, strict, error = (read_document(target) if existing else ({}, True, None))
    if error or not isinstance(document, dict):
        return [action("opencode-plugin", "manual", f"{target} could not be read ({error})")]
    plugins = document.get("plugins")
    if isinstance(plugins, list) and entry in plugins:
        return [action("opencode-plugin", "ok", f"{target} lists the vitrine")]
    if not strict:
        return [action("opencode-plugin", "manual", f"{target} carries comments, so it is not rewritten",
                       snippet=f'add to its "plugins" array:  "{entry}"')]

    def apply() -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        doc = read_document(target)[0] if target.is_file() else {}
        listed = doc.get("plugins") if isinstance(doc.get("plugins"), list) else []
        doc["plugins"] = [*listed, entry]
        target.write_text(dump(doc), encoding="utf-8", newline="\n")
    return [action("opencode-plugin", "todo", f"list the vitrine in {target}: {entry}", [target], apply)]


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


def claude_commands(plugins: set[str], markets: set[str]) -> list[list[str]]:
    commands = []
    if MARKETPLACE not in markets:
        commands.append(["claude", "plugin", "marketplace", "add", MARKETPLACE_SOURCE])
    commands += [["claude", "plugin", "install", f"{name}@{MARKETPLACE}", "--scope", "user"]
                 for name in CLAUDE_PLUGINS if f"{name}@{MARKETPLACE}" not in plugins]
    return commands


def run_all(commands: list[list[str]]) -> None:
    for command in commands:
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if done.returncode != 0:
            raise RuntimeError(f"`{' '.join(command)}` exited {done.returncode}: "
                               f"{(done.stderr or done.stdout).strip()[-300:]}")


def plan_claude_plugins() -> list[dict]:
    plugins, markets = claude_installed()
    commands = claude_commands(plugins, markets)
    if not commands:
        return [action("claude-plugins", "ok", "marketplace and plugins are installed")]
    text = "; ".join(" ".join(c) for c in commands)
    if shutil.which("claude") is None:
        return [action("claude-plugins", "manual", "`claude` is not on PATH; run: " + text)]
    root = claude_dir()
    writes = [root / "plugins" / "known_marketplaces.json", root / "plugins" / "installed_plugins.json",
              root / "settings.json"]
    return [action("claude-plugins", "todo", "run: " + text, writes, lambda: run_all(commands))]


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
            target.write_text(dump(doc), encoding="utf-8", newline="\n")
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


# ---- desktop app (opt-in) -------------------------------------------------------------------

def desktop_target() -> Path:
    """Where the per-user install puts the app: the NSIS default, or the AppImage this script places."""
    if WINDOWS:
        local = os.environ.get("LOCALAPPDATA") or home() / "AppData" / "Local"
        return Path(local) / "quenching" / "quenching-desktop.exe"
    return home() / ".local" / "bin" / "quenching.AppImage"


def desktop_asset(version: str) -> str:
    return f"quenching_{version}_x64-setup.exe" if WINDOWS else f"quenching_{version}_amd64.AppImage"


def _fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as response:
        return response.read()


def _install_desktop(version: str, asset: str) -> None:
    base = f"{os.environ.get('QUENCHING_DESKTOP_RELEASES', DESKTOP_RELEASES).rstrip('/')}/{version}"
    listed = {}
    for line in _fetch(f"{base}/SHA256SUMS").decode("utf-8").splitlines():
        digest, _, name = line.partition("  ")
        if name:
            listed[name.strip()] = digest
    if asset not in listed:
        raise RuntimeError(f"the {version} release lists no {asset} in its SHA256SUMS")
    data = _fetch(f"{base}/{asset}")
    if hashlib.sha256(data).hexdigest() != listed[asset]:
        raise RuntimeError(f"{asset} does not match its SHA-256; nothing was installed")
    if WINDOWS:
        installer = REPO / ".quenching" / "bootstrap" / "downloads" / asset
        installer.parent.mkdir(parents=True, exist_ok=True)
        installer.write_bytes(data)
        subprocess.run([str(installer), "/S"], check=True)
        return
    target = desktop_target()
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    partial.write_bytes(data)
    os.chmod(partial, 0o755)
    os.replace(partial, target)


def plan_desktop() -> list[dict]:
    target = desktop_target()
    if target.is_file():
        return [action("desktop-app", "ok", f"{target} is installed")]
    if not WINDOWS and shutil.which("quenching-desktop"):
        return [action("desktop-app", "ok", "quenching-desktop is installed by the package manager")]
    if not (WINDOWS or sys.platform.startswith("linux")):
        return [action("desktop-app", "manual", "the desktop app is built for Linux and Windows only")]
    version = CONFIG.get("version", "")
    asset = desktop_asset(version)
    how = "run it with /S (per user, no administrator)" if WINDOWS else f"place it at {target}"
    return [action("desktop-app", "todo", f"download {asset} from the {version} release, check its "
                   f"SHA-256 and {how}", [target], lambda: _install_desktop(version, asset))]


# ---- driver ---------------------------------------------------------------------------------

def build_plan(backup: Path, checkout: str | None = None, desktop: bool = False) -> list[dict]:
    harnesses = CONFIG.get("harnesses", [])
    out = plan_launcher(backup)
    if "claude" in harnesses:
        out += plan_python()
    if "opencode" in harnesses:
        out += plan_opencode_depth() + plan_opencode_plugin(checkout)
    if "claude" in harnesses:
        out += plan_claude_plugins()
    if CONFIG.get("vscode"):
        out += plan_vscode()
    if desktop:
        out += plan_desktop()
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
    parser.add_argument("--quenching-checkout", default=None,
                        help="a quenching checkout, for the OpenCode vitrine path")
    parser.add_argument("--desktop", action="store_true",
                        help="also install the quenching desktop app, per user (opt-in)")
    args = parser.parse_args(argv)
    stamp = time.strftime("%Y%m%dT%H%M%S")
    backup = REPO / ".quenching" / "bootstrap" / "backups" / stamp
    try:
        actions = build_plan(backup, args.quenching_checkout, args.desktop)
    except OSError as exc:
        print(f"bootstrap: {exc}", file=sys.stderr)
        return 2
    print(f"quenching bootstrap {CONFIG.get('version', '')} — {REPO}")
    report(actions)
    if not args.desktop:
        print("  optional: the quenching desktop app (the portal in the tray); rerun with --desktop")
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
    remaining = [a for a in build_plan(backup, args.quenching_checkout, args.desktop) if a["state"] in ("todo", "manual")]
    return 1 if remaining else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

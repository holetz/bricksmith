"""Whether the OpenCode `quenching-guard` plugin is configured, for `cq doctor` and `cq deploy`.

OpenCode does not run the hooks of `.claude/settings.json`: only the plugin refuses there, and it is
not always installed. This reads the project and the global OpenCode configuration and plugin
directories and names the guards a session without it lacks. Report only: nothing here writes a file; `cq deploy` installs the plugin under `.opencode/plugins/`.
"""
from __future__ import annotations

import os
import subprocess

from quenching.common.deploy import read_manifest
from quenching.common.jsonc import jsonc_loads

NAMES = ("quenching-guard", "opencode-guard")
PACKAGE = "quenching-guard"
PATH_PREFIXES = ("./", "../", ".\\", "..\\", "~", "file:")
KEYS = ("plugins", "plugin")
PROJECT_FILES = ("opencode.json", "opencode.jsonc",
                 os.path.join(".opencode", "opencode.json"),
                 os.path.join(".opencode", "opencode.jsonc"))
PLUGIN_DIR = os.path.join(".opencode", "plugins")
GITHOOKS = ".agents/quenching/assets/githooks"
HOOKS = ("commit-msg", "pre-commit", "pre-push")

# Where `cq deploy` installs the plugin package and what it reads it from, relative to the source
# root; `cq git audit` proves the installed copies against the same declaration.
OPENCODE_PLUGIN = ".opencode/plugins/quenching-guard"
GUARD_PAYLOAD = "assets/opencode-guard"
GUARD_SOURCES = (GUARD_PAYLOAD, "../integrations/opencode-guard")
GUARD_FILES = ("package.json", "README.md", "src")

# What refuses nothing in an OpenCode session without the plugin.
MISSING = (
    "guard-shell (forced push, `gh pr merge --admin`, a worktree outside the slots, a `.env` copy)",
    "guard-edits (the generated surface, the primary checkout from a linked worktree)",
    "deny-claude-coauthor in a PR text (a commit message is still judged by the commit-msg githook)",
    "the native worktree_create tool (only detected and collected, never refused)",
)


def _entries(document) -> list[str]:
    names: list[str] = []
    if not isinstance(document, dict):
        return names
    for key in KEYS:
        value = document.get(key)
        for item in value if isinstance(value, list) else []:
            if isinstance(item, list) and item:
                item = item[0]
            if isinstance(item, str):
                names.append(item)
    return names


def _holds_hook(root: str, value: str) -> bool:
    """Whether `value`, resolved from the working tree root, is a directory holding at least one
    shipped hook as an executable file."""
    path = os.path.join(root, os.path.expanduser(value))
    return any(os.path.isfile(hook) and os.access(hook, os.X_OK)
               for hook in (os.path.join(path, name) for name in HOOKS))


def _hooks_path(root: str) -> tuple[bool | None, str | None]:
    """`(githooks, hooksPath)`: active only when `core.hooksPath` is set and holds a shipped hook
    as an executable file, so a wrapper directory counts and a missing or empty one does not;
    `None` unreadable."""
    try:
        done = subprocess.run(["git", "-C", root, "config", "--get", "core.hooksPath"],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None, None
    if done.returncode not in (0, 1):
        return None, None
    value = done.stdout.strip()
    return (_holds_hook(root, value), value) if value else (False, None)


def _shipped(root: str, value: str) -> bool:
    """Whether `value` resolves, from the working tree root, to the shipped githooks directory."""
    path = os.path.join(root, os.path.expanduser(value))
    return os.path.realpath(path) == os.path.realpath(os.path.join(root, GITHOOKS))


def _unique(paths: list[str]) -> list[str]:
    """`paths` without a repeat of the same real file or directory, first occurrence kept: an
    `OPENCODE_CONFIG` or `OPENCODE_CONFIG_DIR` that names the default location is one source."""
    seen, kept = set(), []
    for path in paths:
        real = os.path.realpath(path)
        if real not in seen:
            seen.add(real)
            kept.append(path)
    return kept


def _plugin_dirs(root: str, env: dict) -> list[str]:
    """The directories OpenCode loads plugin files from: the project's `.opencode/plugins/`, the
    global `$XDG_CONFIG_HOME/opencode/plugins/` (default `~/.config/opencode/plugins/`) and
    `$OPENCODE_CONFIG_DIR/plugins/`."""
    home = env.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    dirs = [os.path.join(root, PLUGIN_DIR), os.path.join(home, "opencode", "plugins")]
    if env.get("OPENCODE_CONFIG_DIR"):
        dirs.append(os.path.join(env["OPENCODE_CONFIG_DIR"], "plugins"))
    return dirs


FILE_SUFFIXES = (".ts", ".js")
ENTRY_NAMES = ("server", "index")
ENTRY_SUFFIXES = (".ts", ".tsx", ".js")


def _manifest(path: str) -> dict | None:
    """The `package.json` of the directory `path`, or `None` absent or unreadable."""
    try:
        with open(os.path.join(path, "package.json"), encoding="utf-8") as handle:
            manifest = jsonc_loads(handle.read())
    except (OSError, ValueError):
        return None
    return manifest if isinstance(manifest, dict) else None


def _package(path: str) -> bool:
    """Whether OpenCode loads a server part from the package directory `path`: a `package.json`
    with `name` and `exports`, else a root `server` or `index` with `.ts`, `.tsx` or `.js`."""
    manifest = _manifest(path)
    if manifest and manifest.get("name") and manifest.get("exports"):
        return True
    return any(os.path.isfile(os.path.join(path, name + suffix))
               for name in ENTRY_NAMES for suffix in ENTRY_SUFFIXES)


def _loaded(plugin_dir: str, name: str) -> bool:
    """Whether OpenCode loads `name` from a plugin directory: a direct `.ts`/`.js` file, or an
    immediate plugin package directory (opencode.ai/docs/plugins §Discover)."""
    if not any(n in name for n in NAMES):
        return False
    path = os.path.join(plugin_dir, name)
    if os.path.isfile(path):
        return name.endswith(FILE_SUFFIXES)
    return os.path.isdir(path) and _package(path)


def _is_path(entry: str) -> bool:
    return os.path.isabs(entry) or entry.startswith(PATH_PREFIXES)


def _owner(path: str) -> str | None:
    """The `name` of the nearest `package.json` at or above the directory `path`."""
    while True:
        manifest = _manifest(path)
        if manifest is not None:
            return manifest.get("name")
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent


def _configured(entry: str, config_dir: str) -> bool:
    """Whether a `plugins` entry is the guard: a package name only as the exact `quenching-guard`
    (with or without `@<version>`); a path, resolved from the declaring file's directory, only when
    it exists and is that package's directory or a `.ts`/`.js` file inside it."""
    if not _is_path(entry):
        return entry == PACKAGE or entry.startswith(PACKAGE + "@")
    if entry.startswith("file:"):
        entry = entry[len("file://"):] if entry.startswith("file://") else entry[len("file:"):]
    path = os.path.join(config_dir, os.path.expanduser(entry))
    if os.path.isdir(path):
        return (_manifest(path) or {}).get("name") == PACKAGE
    return (os.path.isfile(path) and path.endswith(FILE_SUFFIXES)
            and _owner(os.path.dirname(os.path.abspath(path))) == PACKAGE)


def guard_report(root: str, env: dict | None = None, *,
                 harnesses: list[str] | None = None) -> dict | None:
    """`{installed, source, sources, duplicates, checked, unreadable, missing, githooks, hooksPath, shipped}` when the `opencode` harness is
    deployed (`harnesses`, else the deploy manifest); `None` anywhere else."""
    if harnesses is None:
        harnesses = (read_manifest(root) or {}).get("harnesses") or []
    if "opencode" not in harnesses:
        return None
    from quenching.deploy.mcpfiles import global_config_paths
    env = os.environ if env is None else env
    paths = [os.path.join(root, rel) for rel in PROJECT_FILES]
    paths += global_config_paths(env)
    paths = _unique(paths)
    checked, unreadable, sources = [], [], []
    for path in paths:
        if not os.path.isfile(path):
            continue
        checked.append(path)
        try:
            with open(path, encoding="utf-8") as handle:
                document = jsonc_loads(handle.read())
        except (OSError, ValueError):
            unreadable.append(path)
            continue
        config_dir = os.path.dirname(path)
        entry = next((e for e in _entries(document) if _configured(e, config_dir)), None)
        if entry is not None:
            sources.append({"path": path, "entry": entry})
    for plugin_dir in _unique(_plugin_dirs(root, env)):
        try:
            names = sorted(os.listdir(plugin_dir))
        except OSError:
            continue
        checked.append(plugin_dir)
        for name in names:
            if _loaded(plugin_dir, name):
                sources.append({"path": os.path.join(plugin_dir, name), "entry": name})
    source = sources[0]["path"] if sources else None
    installed = source is not None
    githooks, hooks_path = _hooks_path(root)
    return {"installed": installed, "source": source, "sources": sources,
            "duplicates": sources[1:], "checked": checked,
            "unreadable": unreadable, "missing": [] if installed else list(MISSING),
            "githooks": githooks, "hooksPath": hooks_path,
            "shipped": None if hooks_path is None else _shipped(root, hooks_path)}


def _hooks_text(report: dict) -> str:
    if report["githooks"] is None:
        return "the githooks could not be read"
    if report["githooks"]:
        text = "only the githooks (commit message, identity, protected branch) still judge"
        if not report.get("shipped"):
            # A set core.hooksPath is never overwritten: name what it must reach instead.
            text += (f", through core.hooksPath {report.get('hooksPath')}, whose hooks must call "
                     f"{GITHOOKS}")
        return text
    if report.get("hooksPath"):
        # Set but holding no executable shipped hook: report it, never tell to overwrite it.
        return (f"the githooks are inactive too: core.hooksPath {report['hooksPath']} holds no "
                f"executable shipped hook ({', '.join(HOOKS)}); its hooks must call {GITHOOKS}")
    return (f"the githooks are inactive too: git config core.hooksPath {GITHOOKS} "
            "(or `.agents/quenching/bin/cq git hooks --write`)")


def _duplicate_text(report: dict) -> str:
    """`opencode-guard-duplicate` with every source that loads the guard and the entry to remove
    from all but the first (nothing is removed here: the user's own configuration is theirs)."""
    extras = "; ".join(f"{d['path']} (entry `{d['entry']}`)" for d in report["duplicates"])
    return (f"opencode-guard-duplicate: the guard loads from {len(report['sources'])} sources, "
            f"so each shell, edit and worktree_create is judged twice; keep {report['source']} "
            f"and remove {extras}")


def guard_line(report: dict | None) -> str | None:
    """One line for `cq doctor`; `None` where the harness is not deployed."""
    if report is None:
        return None
    if report["installed"]:
        line = f"opencode: quenching-guard configured in {report['source']}"
        if report.get("duplicates"):
            line += f" — {_duplicate_text(report)}"
        return line
    where = ", ".join(report["checked"]) or "no OpenCode configuration file"
    unreadable = (f" ({len(report['unreadable'])} unreadable)" if report["unreadable"] else "")
    return (f"opencode: quenching-guard not found in {where}{unreadable} — an OpenCode session "
            f"refuses nothing of: {'; '.join(report['missing'])}; {_hooks_text(report)} "
            "(nothing installed)")


def deploy_warning(report: dict | None) -> list[str]:
    """The one-line `cq deploy` warning when the plugin is not configured. The deploy calls it only
    when its source carries no plugin, so it never recommends a plain `cq deploy --write`."""
    if report is not None and report.get("duplicates"):
        return [f"opencode: {_duplicate_text(report)}"]
    if report is None or report["installed"]:
        return []
    return ["opencode: the quenching-guard plugin is not in the OpenCode configuration or plugin "
            "folder, and this source does not carry it (deploy from a complete quenching checkout "
            "or a wheel that does); without it an OpenCode session refuses no shell, edit or worktree_create guard — "
            "`cq doctor` lists them"]

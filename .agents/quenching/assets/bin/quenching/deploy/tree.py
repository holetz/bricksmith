"""The deterministic target tree `cq deploy` writes.

The tree is built in memory and applied by `cli`; nothing here touches the target.  Generated
files are the vendored payload, one skill per selected command, the Claude bridge and the Claude
agent definitions.  `AGENTS.md` and `.agents/quenching.json` are seeds: created only when absent.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path, PurePosixPath

from quenching.common.deploy import dumps_hash_manifest, read_manifest
from quenching.common.workspace import TASKS_PATH, snippet as workspace_snippet, tasks_snippet
from quenching.common.version import VERSION
from quenching.components.commands import bridge
from quenching.deploy import bootstrap as deploy_bootstrap
from quenching.deploy import mcpfiles
from quenching.deploy import rules as deploy_rules
from quenching.deploy import settings as claude_settings
from quenching.deploy import translate

PAYLOAD = ".agents/quenching"
SKILLS = ".agents/skills"
RULES = ".agents/rules"
CLAUDE_RULES = ".claude/rules"
GITHUB_INSTRUCTIONS = ".github/instructions"
CLAUDE_SKILLS = ".claude/skills"
CLAUDE_AGENTS = ".claude/agents"
OPENCODE_AGENTS = ".opencode/agents"
GITHUB_AGENTS = ".github/agents"
# What the manifest records for a file in the plugin's own source repository instead of its sha256.
# There every generated file is a function of a tracked source, so a per-file hash only makes two
# PRs that change the same file conflict on its manifest line (spec 520).
SOURCE_DERIVED = "source"
MODULE_SHORT = {
    "quenching-specs": "specs",
    "quenching-git": "git",
    "quenching-knowledge": "knowledge",
    "quenching-components": "components",
    "quenching-design": "design",
    "quenching-ops": "ops",
    "quenching-proof": "proof",
    "quenching-toolchain": "toolchain",
    "quenching-delivery": "delivery",
    "quenching-security": "security",
    "quenching-opensource": "opensource",
}
CORE = "specs,git,knowledge,components"
# A manifest recorded before the split names `quenching-align`: it stood for the two verticals now apart.
MODULE_ALIAS = {"align": "knowledge,components", "quenching-align": "knowledge,components"}
FRONT_BY_MODULE = {
    "quenching-specs": ("specs",),
    "quenching-git": ("git",),
    "quenching-knowledge": ("knowledge",),
    "quenching-components": ("components",),
    "quenching-design": ("design",),
    "quenching-ops": ("ops",),
    "quenching-proof": ("proof",),
    "quenching-toolchain": ("toolchain",),
    "quenching-delivery": ("delivery",),
    "quenching-security": ("security",),
    "quenching-opensource": ("opensource",),
}
ASSETS_BY_MODULE = {
    "quenching-specs": ("assets/specs", "assets/portal"),
    "quenching-knowledge": ("assets/knowledge", "assets/zensical"),
    "quenching-design": ("assets/design",),
    "quenching-opensource": ("assets/opensource",),
}
MARKDOWN_DIRS = ("references", "assets/templates", "assets/knowledge", "assets/zensical",
                 "assets/design", "assets/opensource", "assets/specs")
IGNORE = {"__pycache__", "tests", "evals", "checks"}


class DeployError(ValueError):
    pass


def source_root() -> Path:
    """The installed plugin root that carries `assets/`, `skills/` and `references/`."""
    return Path(__file__).resolve().parents[4]


def self_hosted(target: Path) -> bool:
    """The target is the plugin's source repository: it tracks the source the deploy builds from.

    Decided by the target, never by which copy of `cq` runs, so the source launcher and the
    vendored one write the same manifest.
    """
    return (target / "quenching" / "assets" / "modules.json").is_file()


def source_commit(source: Path) -> str | None:
    """The commit the source checkout stands on, or `None` for a wheel or a tree git does not own."""
    if not (source / ".git").exists():
        return None
    try:
        done = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD"],
                              capture_output=True, text=True, encoding="utf-8",
                              timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    sha = done.stdout.strip()
    return sha if done.returncode == 0 and len(sha) == 40 else None


def _is_build(path: Path) -> bool:
    return "__pycache__" in path.parts or path.suffix in (".pyc", ".pyo")


def _mode(path: Path) -> int:
    return 0o755 if path.stat().st_mode & 0o111 else 0o644


def eol_canonical(data: bytes) -> bytes:
    """Text with LF line ends — the bytes git keeps in the index.

    A `core.autocrlf` checkout holds CRLF in the work tree for the same blob, in the source and in
    the target alike. Binary data (a NUL byte, or not UTF-8) is returned untouched.
    """
    if b"\r\n" not in data or b"\0" in data:
        return data
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    return data.replace(b"\r\n", b"\n")


def _read(path: Path) -> bytes:
    """A source file as the index holds it; `read_text` already gives LF on the translated paths."""
    return eol_canonical(path.read_bytes())


def _add(tree: dict[str, tuple[bytes, int]], rel: str, data: bytes, mode: int = 0o644) -> None:
    tree[PurePosixPath(rel).as_posix()] = (data, mode)


def _add_tree(tree: dict, source: Path, rel: str, transform=None, exclude=IGNORE) -> None:
    root = source / rel
    if not root.exists():
        return
    paths = [root] if root.is_file() else sorted(root.rglob("*"))
    for path in paths:
        if not path.is_file() or _is_build(path) or any(part in exclude for part in path.parts):
            continue
        relative = path.relative_to(source).as_posix()
        data = _read(path)
        if transform is not None and path.suffix == ".md":
            data = transform(data.decode("utf-8")).encode("utf-8")
        _add(tree, PAYLOAD + "/" + relative, data, _mode(path))


def load_modules(source: Path) -> dict:
    return json.loads((source / "assets" / "modules.json").read_text(encoding="utf-8"))


def normalize_modules(values: list[str] | None, manifest: dict) -> list[str]:
    # Registry order, never a set's: `all` lands in the deploy manifest, compared byte for byte.
    owned = [module["name"] for module in manifest["modules"] if "owned" in module]
    known = set(owned)
    selected: list[str] = []
    for raw in values or ["core"]:
        token = raw.strip()
        if not token:
            continue
        if token == "core":
            token = CORE
        elif token == "all":
            token = ",".join(MODULE_SHORT[name] for name in owned)
        parts = []
        for part in token.split(","):
            parts += MODULE_ALIAS.get(part.strip(), part).split(",")
        for part in parts:
            part = part.strip()
            if not part:
                continue
            name = part if part.startswith("quenching-") else "quenching-" + part
            if name not in known:
                raise DeployError(f"unknown module: {part}")
            if name not in selected:
                selected.append(name)
    if "quenching-specs" not in selected:
        # The one `cq` owner is not optional in a deployed target.
        selected.insert(0, "quenching-specs")
    return selected


def profiles_for(modules: list[str]) -> list[str]:
    fronts: list[str] = []
    for module in modules:
        for front in FRONT_BY_MODULE.get(module, ()):
            if front not in fronts:
                fronts.append(front)
    local = [front for front in ("knowledge", "components", "design", "ops", "proof", "toolchain",
                                 "delivery", "opensource") if front in fronts]
    return (["specs"] if "quenching-specs" in modules else []) + local


def _selected_modules(manifest: dict, modules: list[str]) -> list[dict]:
    return [module for module in manifest["modules"] if module.get("name") in modules]


def _packages(selected: list[dict]) -> list[str]:
    packages: list[str] = []
    for module in selected:
        owned = module.get("owned", {})
        for package in [*owned.get("packages", []),
                        *module.get("generatedSupport", {}).get("packages", [])]:
            if package not in packages:
                packages.append(package)
    return packages


def _reference_folders(source: Path, manifest: dict, selected: list[dict]) -> list[str]:
    """The `references/` entries this deploy publishes: a file at the top, and a folder that no module
    lists or that a selected module lists in `generatedSupport.references`. A front's text
    (`<front>-align/`) is listed by its own module only, so a front not installed carries none."""
    root = source / "references"
    if not root.is_dir():
        return []
    listed = {ref for module in manifest["modules"]
              for ref in module.get("generatedSupport", {}).get("references", [])}
    wanted = {ref for module in selected
              for ref in module.get("generatedSupport", {}).get("references", [])}
    return ["references/" + path.name for path in sorted(root.iterdir())
            if not path.is_dir() or path.name not in listed or path.name in wanted]


def _agents(source: Path) -> dict[str, Path]:
    return {path.stem: path for path in sorted((source / "agents").glob("*.md"))}


def _agents_md(target: Path, dirs: tuple[str, ...]) -> str:
    docs = target / "docs" / "index.md"
    knowledge = ("- Durable knowledge: [`docs/index.md`](docs/index.md).\n" if docs.is_file()
                 else "- Durable knowledge: run `/quenching-align knowledge` to install the "
                      "`/docs/` bundle.\n")
    if CLAUDE_SKILLS in dirs:
        skills = "- Skills: `.agents/skills/` (source) and `.claude/skills/` (generated copy).\n"
    else:
        skills = ("- Skills: `.agents/skills/` (source; a target's own skill is authored "
                  "here).\n")
    interface = (
        "This repository uses quenching. The editable automation surface is `.agents/`; the\n"
        "Claude Code bridge under `.claude/skills/` is generated from it.\n\n"
        if CLAUDE_SKILLS in dirs else
        "This repository uses quenching. The editable automation surface is `.agents/`.\n\n"
    )
    return (
        "# AGENTS.md\n\n"
        + interface +
        "- Configuration: [`.agents/quenching.json`](.agents/quenching.json).\n"
        + knowledge + skills +
        "- Deployed runtime: `.agents/quenching/` (generated; do not edit).\n"
        "- Upgrade with `cq deploy --write` from a new quenching release; never edit a generated "
        "file.\n"
    )


def _seed_config(target: Path, profiles: list[str]) -> str:
    from quenching.config.seed import seed_document
    document = seed_document(str(target))
    # Deploy installs the surface; it does not choose a specs backend. The target's own
    # `/quenching-align knowledge` (or `cq doctor --setup`) records that decision.
    document.pop("backend", None)
    shared = document.setdefault("shared", {})
    shared["profiles"] = {"installed": profiles}
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def _uvx_shim(version: str) -> tuple[bytes, bytes]:
    source = f"git+https://github.com/holetz/quenching@{version}#subdirectory=quenching"
    sh = ("#!/usr/bin/env sh\n"
          f"exec uvx --from \"{source}\" cq \"$@\"\n")
    cmd = ("@echo off\r\n"
           f"uvx --from \"{source}\" cq %*\r\n")
    return sh.encode(), cmd.encode()


_VENDOR_SH = '''#!/usr/bin/env python3
"""cq — the launcher of this deployed surface, generated by `cq deploy`; do not edit.

It runs `../assets/bin/cq` and hands the shell cq's own exit code (0 ok / 1 findings / 2 refusal),
which every command body branches on. On POSIX it re-executes with `os.execv`, one process. On
Windows `os.execv` joins the arguments unquoted, so one with a space arrives split, and a second
interpreter per call is scanned again by the target's antivirus; there the launcher puts
`assets/bin` on `sys.path` (the `sys.path[0]` Python would build from the script's directory, which
`cq` needs to reach its `quenching` package) and calls `main` in the same process. The root comes
from `__file__`, never
from a variable the harness expands.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
REAL = os.path.join(ROOT, "assets", "bin", "cq")

if os.name == "nt":
    import runpy
    sys.path.insert(0, os.path.dirname(REAL))
    cq = runpy.run_path(REAL)  # run_name is not "__main__", so cq's own UTF-8 forcing never ran
    cq["force_utf8_streams"]()
    sys.exit(cq["main"](sys.argv[1:]))
os.execv(sys.executable, [sys.executable, REAL, *sys.argv[1:]])
'''

_VENDOR_CMD = (
    "@echo off\r\n"
    "rem cq launcher for a Windows PATH: runs ..\\assets\\bin\\cq with Python and hands back its exit code.\r\n"
    "setlocal\r\n"
    'set "CQ=%~dp0..\\assets\\bin\\cq"\r\n'
    "where py >nul 2>nul\r\n"
    "if %ERRORLEVEL% EQU 0 (\r\n"
    '  py -3 "%CQ%" %*\r\n'
    ") else (\r\n"
    '  python "%CQ%" %*\r\n'
    ")\r\n"
    "exit /b %ERRORLEVEL%\r\n"
)


def skill_dirs(harnesses: list[str]) -> tuple[str, ...]:
    """The directories this deploy publishes skills into: `.agents/skills`, always, and the
    `.claude/skills` projection when `claude` is declared.

    `.agents/skills` is the source whatever the harnesses, for the generated skills as for the
    target's own. Measured 2026-11-25: Claude Code 2.1.332 reads `.claude/skills` only, Codex
    0.165.0 reads `.agents/skills` only, OpenCode reads both (the `.agents` copy winning a repeated
    name) and VS Code + Copilot Chat deduplicates by name, so the second copy costs no client a
    duplicate skill.
    """
    return (SKILLS, CLAUDE_SKILLS) if "claude" in harnesses else (SKILLS,)


def _without_marker(text: str, name: str) -> str:
    """The source form of a Claude copy.

    A target's vendored payload carries no skill source, so the installed folder is the last-resort
    source for a generated skill; the `.claude` copy's `SKILL.md` carries the bridge marker, and the
    publication loop adds it back only when it writes `.claude`.
    """
    return text.replace(bridge.marker(name) + "\n", "", 1)


def _bridge_tree(tree: dict, target: Path, dirs: tuple[str, ...],
                 generated_names: set[str]) -> None:
    """The target's own skills get the marked Claude copy, when `.claude/skills` is published.

    The deploy's generated skills are written by `build_tree` itself; this manifest lists only
    the target's own files, so `cq components bridge --check` never reads a generated skill as a
    source it lost, and a target with no skill of its own has nothing for the bridge to own.
    """
    if CLAUDE_SKILLS not in dirs:
        return
    source = target / ".agents" / "skills"
    # A file the previous deploy owned is leaving with this write, not the target's: bridging it
    # would re-own a skill whose source the same write deletes.
    owned = (read_manifest(str(target)) or {}).get("files")
    leaving = set(owned) if isinstance(owned, dict) else set()
    manifest: dict[str, str] = {}
    if source.is_dir():
        for folder in sorted(source.iterdir()):
            if not folder.is_dir() or folder.name in generated_names:
                continue
            # A file the previous deploy owned is leaving with this write, not the target's: a
            # folder whose `SKILL.md` is one of those is not a skill any more, and the stray
            # files beside it stay in their `.agents` home.
            if f"{SKILLS}/{folder.name}/{bridge.SKILL_FILE}" in leaving:
                continue
            # Only a folder carrying a `SKILL.md` is a skill, the same rule the bridge's own
            # `expected_tree` reads.
            if not (folder / bridge.SKILL_FILE).is_file():
                continue
            for path in sorted(folder.rglob("*")):
                if not path.is_file():
                    continue
                relative = path.relative_to(source).as_posix()
                if f"{SKILLS}/{relative}" in leaving:
                    continue
                data = _read(path)
                if path.name == bridge.SKILL_FILE and path.parent == folder:
                    data = bridge.with_marker(data.decode("utf-8"), folder.name).encode("utf-8")
                _add(tree, CLAUDE_SKILLS + "/" + relative, data, _mode(path))
                manifest[relative] = hashlib.sha256(data).hexdigest()
    if manifest:
        document = {
            # The bridge's own line: either writer leaves the bytes the other wrote, so a
            # `bridge --write` after a deploy (or the reverse) is not a diff.
            "generator": bridge.GENERATOR,
            "source": SKILLS,
            "verifiedClaudeCode": bridge.VERIFIED_CLAUDE_CODE,
            "files": dict(sorted(manifest.items())),
        }
        _add(tree, CLAUDE_SKILLS + "/.generated-files.json",
             dumps_hash_manifest(document).encode(), 0o644)


def _rules_tree(tree: dict, target: Path, harnesses: list[str],
                projections: list[str]) -> None:
    """The target's `.agents/rules/*.md`, projected to the client directories it reads.

    The source is the target's, like `.agents/skills/`: the deploy never owns it. A client
    directory is written only when a declared client reads it — `.claude/rules/` for the
    `claude` harness, `.github/instructions/` for the `github` projection — and the generated
    copy is in the manifest, so `--check` owns the drift.
    """
    source = target / RULES
    if not source.is_dir():
        return
    claude = "claude" in harnesses
    github = "github" in (projections or [])
    if not claude and not github:
        return
    for path in sorted(source.glob("*.md")):
        if not path.is_file() or _is_build(path):
            continue
        name = path.stem
        claude_document, copilot_document = translate.rule_documents(
            _read(path).decode("utf-8"), name)
        if claude:
            _add(tree, f"{CLAUDE_RULES}/{name}.md", claude_document.encode("utf-8"))
        if github:
            _add(tree, f"{GITHUB_INSTRUCTIONS}/{name}.instructions.md",
                 copilot_document.encode("utf-8"))


def mcp_argv(mcp: dict) -> list[str]:
    """The Python prefix, the vendored entry point and the mount: the whole server for `all`, the
    mounted pillar's own `mcp` for `specs`, and `mcp --only <pillars>` for a named mount (`core`) or
    a comma list, with the name expanded so the registered file says which pillars it publishes."""
    from quenching.mcp import catalog
    mount = mcp["mount"]
    if mount == "all":
        tail = ["mcp"]
    elif mount == "specs":
        tail = ["specs", "mcp"]
    else:
        tail = ["mcp", "--only", ",".join(catalog.mount_pillars(mount))]
    return [*mcp["command"], PAYLOAD + "/assets/bin/cq", *tail]


def _declared_hooks(selected: list[dict]) -> list[dict]:
    return [hook for module in selected for hook in module.get("owned", {}).get("hooks", [])]


def _python_file(target: Path) -> str | None:
    """The target's own Python declaration, as an `actions/setup-python` version file: a
    `.python-version` pin first, then a `pyproject.toml` that really declares `requires-python`
    (setup-python reads the file and fails when the key is absent), else None for the floor."""
    if (target / ".python-version").is_file():
        return ".python-version"
    pyproject = target / "pyproject.toml"
    try:
        text = pyproject.read_text(encoding="utf-8")
    except OSError:
        return None
    return "pyproject.toml" if re.search(r"(?m)^\s*requires-python\s*=", text) else None


def _standards_index(target: Path) -> bool:
    """Whether the target carries the OKF bundle and the standards index the review seed points
    at: `docs/index.md` with `okf_version` in its frontmatter, and `docs/standards/index.md`."""
    if not (target / "docs/standards/index.md").is_file():
        return False
    try:
        text = (target / "docs/index.md").read_text(encoding="utf-8")
    except OSError:
        return False
    parts = text.split("---", 2)
    return len(parts) >= 3 and re.search(r"(?m)^okf_version\s*:", parts[1]) is not None


def generated_surface(tree: dict) -> dict:
    """What the deploy writes, for `guard-edits`: the payload and each generated or bridged skill
    folder as prefixes, every other generated file by its exact path. Seeds, bootstrap files and
    the merged harness files are not in `tree`, so they stay the user's."""
    prefixes, files = {PAYLOAD + "/"}, []
    for rel in tree:
        if rel.startswith(PAYLOAD + "/"):
            continue
        home = next((home for home in (SKILLS, CLAUDE_SKILLS) if rel.startswith(home + "/")), None)
        folder, separator, _ = rel[len(home) + 1:].partition("/") if home else ("", "", "")
        if separator:
            prefixes.add(f"{home}/{folder}/")
        else:
            files.append(rel)
    return {"prefixes": sorted(prefixes), "files": sorted(files)}


def build_tree(source: Path, target: Path, modules: list[str], harnesses: list[str],
               runtime: str = "vendor", profiles: list[str] | None = None,
               mcp: dict | None = None, python: list[str] | None = None,
               hooks_python: list[str] | None = None,
               projections: list[str] | None = None,
               workspace: bool = False,
               worktree_setup: str | None = None,
               dispatch: dict | None = None) -> dict:
    manifest = load_modules(source)
    selected = _selected_modules(manifest, modules)
    if not selected:
        raise DeployError("no module selected")
    packages = _packages(selected)
    # The registered whole server replaces every `cq` verb it serves: the grants the harness reads
    # drop that shell door unless `shared.mcp.cliFallback` keeps both.
    narrow = bool(mcp) and mcp["mount"] == "all" and not mcp.get("cliFallback")
    # A named mount publishes fewer tools: the grants it writes never name a tool the server does
    # not publish, so `.claude/agents` and `.opencode/agents` do not declare phantom tools.
    from quenching.mcp import catalog as mcp_catalog
    mount = (None if not mcp or mcp["mount"] == "all"
             else frozenset(mcp_catalog.mount_pillars(mcp["mount"])))
    missing = [package for package in packages
               if not (source / "assets" / "bin" / "quenching" / package).is_dir()]
    if missing:
        raise DeployError("source does not carry the selected module packages: "
                          + ", ".join(sorted(missing)))
    tree: dict[str, tuple[bytes, int]] = {}
    # The folders this deploy writes whole: a file in one of them that the new tree does not carry
    # is no one's, so the plan deletes it even when no manifest ever listed it.
    sweep: list[str] = []

    def whole(rel: str, transform=None) -> None:
        _add_tree(tree, source, rel, transform)
        if (source / rel).is_dir():
            sweep.append(PAYLOAD + "/" + rel)

    # Payload: the runtime and the shared procedure the conductor reads.
    if runtime == "vendor":
        for package in packages:
            whole("assets/bin/quenching/" + package)
        # quenching_launch.py is the wheel entry point only (the build maps it to launch.py);
        # the vendored target runs the generated bin/cq, so a clone and a uvx deploy write the same tree.
        _add_tree(tree, source, "assets/bin/cq")
        _add(tree, PAYLOAD + "/bin/cq", _VENDOR_SH.encode(), 0o755)
        _add(tree, PAYLOAD + "/bin/cq.cmd", _VENDOR_CMD.encode(), 0o644)
    _add_tree(tree, source, "assets/modules.json")
    _add_tree(tree, source, "VERSION")
    for rel in _reference_folders(source, manifest, selected):
        _add_tree(tree, source, rel, translate.reference_document)
    if (source / "references").is_dir():
        sweep.append(PAYLOAD + "/references")
    whole("assets/templates", translate.reference_document)
    whole("assets/translation")
    # The git hooks: inert until a clone points `core.hooksPath` at them. Their Python bodies travel
    # with them; `commit-msg` also borrows the agent identity list of the co-authorship guard.
    whole("assets/githooks")
    for name in ("commit-msg", "deny-claude-coauthor", "protect-branches", "_rules"):
        _add_tree(tree, source, f"assets/hooks/{name}.py")
    # The bootstrap template travels with the payload so a vendored deploy renders it too.
    whole("assets/bootstrap")
    for module in selected:
        for rel in ASSETS_BY_MODULE.get(module["name"], ()):
            whole(rel, translate.reference_document)
    # The hooks the selected modules declare, installed in `.claude/settings.json` by `cli`; Claude
    # Code and the GitHub Copilot harness both read that file, so the bodies travel with `claude`.
    hooks = _declared_hooks(selected) if "claude" in harnesses else []
    # `shared.dispatch`: the PreToolUse timeout the target declared, and its own bodies, which
    # join the dispatcher entry of their pair and stay where the repository keeps them.
    dispatch = dispatch or {}
    if hooks and dispatch.get("timeout"):
        hooks = [{**hook, "timeout": dispatch["timeout"]} if hook["event"] == "PreToolUse" else hook
                 for hook in hooks]
    project = list(dispatch.get("bodies") or []) if "claude" in harnesses else []
    # Every entry runs the dispatcher, which runs the bodies; both travel.
    if hooks or project:
        _add_tree(tree, source, f"assets/hooks/{claude_settings.DISPATCH}.py")
        sweep.append(PAYLOAD + "/assets/hooks")
    for hook in hooks:
        _add_tree(tree, source, f"assets/hooks/{hook['name']}.py")

    # The payload's agents are the source a target-local deploy re-reads: never narrowed.
    for name, path in _agents(source).items():
        _add(tree, f"{PAYLOAD}/agents/{name}.md",
             translate.agent_document(path.read_text(encoding="utf-8"), name).encode(), _mode(path))
    sweep += [PAYLOAD + "/agents", PAYLOAD + "/bin"]

    if runtime == "uvx":
        sh, cmd = _uvx_shim(VERSION)
        _add(tree, PAYLOAD + "/bin/cq", sh, 0o755)
        _add(tree, PAYLOAD + "/bin/cq.cmd", cmd, 0o644)

    # A skill is its whole folder: the `SKILL.md` and the `references/` beside it. Each skill is
    # rendered once, written in `.agents/skills` and projected into `.claude/skills` with `claude`.
    dirs = skill_dirs(harnesses)
    # A module outside the selection whose mirror the target already tracks: the files stay, so
    # they are regenerated from the source like a selected module's, never left to age while
    # `--check` reads green. A module the target never carried adds nothing.
    # A folder the last deploy owned is a module the caller just deselected: that one leaves with
    # the write, it is not a mirror.
    outside = [module for module in manifest["modules"] if module not in selected]
    previous = read_manifest(str(target)) or {}
    left = set(previous.get("files") or {})
    kept_before = set(previous.get("mirrors") or [])
    mirrored: list[str] = []
    folders: list[str] = []

    def kept(rel: str, marker: str) -> bool:
        present = ((target / rel / marker).is_file() if marker != "*.py"
                   else any((target / rel).glob("*.py")))
        return present and (rel in kept_before
                            or not any(owned.startswith(rel + "/") for owned in left))

    for package in _packages(outside):
        folder = "assets/bin/quenching/" + package
        if package not in packages and kept(PAYLOAD + "/" + folder, "*.py") and (source / folder).is_dir():
            before = set(tree)
            folders.append(PAYLOAD + "/" + folder)
            whole(folder)
            mirrored.extend(sorted(set(tree) - before))

    skill_names: list[str] = []
    generated: dict[str, dict[str, tuple[bytes, int]]] = {}
    mirrors: set[str] = set()
    # A skill mirror is read from either copy, or from a home a manifest recorded: a target
    # deployed for a claude-only client before `.agents/skills` became the source carries it only
    # under `.claude/skills`. The source stays the truth and the copy is re-asserted in both.
    skill_sources = [(name, True) for module in selected for name in module["owned"]["skills"]]
    skill_sources += [(name, False) for module in outside
                      for name in module.get("owned", {}).get("skills", [])
                      if any(kept(home + "/" + name, bridge.SKILL_FILE)
                             or f"{home}/{name}" in kept_before for home in (SKILLS, CLAUDE_SKILLS))
                      # A vendored payload carries no skill source, so the installed mirror
                      # `kept` just found is its only truth, re-asserted byte for byte below.
                      and ((source / "skills" / name).is_dir()
                           or not (source / "skills").is_dir())]
    # A `.claude` copy an earlier deploy wrote cites its files under `.claude/skills/<name>/`;
    # read back as the source, it cites them at the source again.
    names = sorted({name for name, _ in skill_sources}, key=len, reverse=True)

    def at_source(text: str) -> str:
        for skill in names:
            text = text.replace(f"{CLAUDE_SKILLS}/{skill}/", f"{SKILLS}/{skill}/")
        return text

    for name, chosen in skill_sources:
        if name in skill_names:
            continue
        if chosen:
            skill_names.append(name)
        else:
            mirrors.add(name)
        root = source / "skills" / name
        # A vendored payload carries no skill source: the installed folder is already the
        # generated form, so it is re-asserted byte for byte.
        installed = not root.is_dir()
        from_claude = False
        if installed:
            root = target / SKILLS / name
        if installed and not root.is_dir():
            # A target a claude-only deploy wrote before `.agents/skills` became the source has the
            # generated form only in `.claude/skills`.
            root = target / CLAUDE_SKILLS / name
            from_claude = root.is_dir()
        if not root.is_dir():
            continue
        files = generated.setdefault(name, {})
        for path in sorted(root.rglob("*")):
            if not path.is_file() or _is_build(path):
                continue
            rel = path.relative_to(root).as_posix()
            if installed:
                data = _read(path)
                if from_claude and rel == "SKILL.md":
                    data = _without_marker(data.decode("utf-8"), name).encode("utf-8")
                if from_claude and path.suffix == ".md":
                    data = at_source(data.decode("utf-8")).encode("utf-8")
            elif rel == "SKILL.md":
                data = translate.skill_document(path.read_text(encoding="utf-8"), name,
                                                narrow, mount).encode("utf-8")
            elif path.suffix == ".md":
                data = translate.reference_document(
                    path.read_text(encoding="utf-8")).encode("utf-8")
            else:
                data = _read(path)
            files[rel] = (data, _mode(path))

    for name, files in generated.items():
        sweep.extend(f"{out}/{name}" for out in dirs)
        for rel, (data, mode) in files.items():
            for out in dirs:
                bridged = (bridge.with_marker(data.decode("utf-8"), name).encode("utf-8")
                           if out == CLAUDE_SKILLS and rel == bridge.SKILL_FILE else data)
                _add(tree, f"{out}/{name}/{rel}", bridged, mode)
                if name in mirrors:
                    mirrored.append(f"{out}/{name}/{rel}")
                    if f"{out}/{name}" not in folders:
                        folders.append(f"{out}/{name}")

    if CLAUDE_SKILLS in dirs:
        _bridge_tree(tree, target, dirs, set(generated))
    if "claude" in harnesses:
        for name, path in _agents(source).items():
            _add(tree, f"{CLAUDE_AGENTS}/{translate.agent_name(name)}.md",
                 translate.agent_document(path.read_text(encoding="utf-8"), name,
                                          narrow, mount).encode(), 0o644)
    if "opencode" in harnesses:
        # OpenCode reads `.opencode/agents/`, not `.claude/agents/`; without this copy a target
        # would keep every skill and lose the operator agents.
        for name, path in _agents(source).items():
            _add(tree, f"{OPENCODE_AGENTS}/{translate.agent_name(name)}.md",
                 translate.opencode_agent_document(path.read_text(encoding="utf-8"), name,
                                                   narrow, mount).encode(),
                 0o644)

    # Path-scoped rules: the target's source in the generic layer, one generated copy per client
    # directory a declared client reads.
    _rules_tree(tree, target, harnesses, projections or [])
    if "github" in (projections or []):
        # The GitHub Copilot harness reads the native format, not the Claude one; a repository
        # declares the projection, so a target without Copilot pays no second register.
        for name, path in _agents(source).items():
            _add(tree, f"{GITHUB_AGENTS}/{translate.agent_name(name)}.agent.md",
                 translate.copilot_agent_document(path.read_text(encoding="utf-8"), name,
                                                  narrow, mount).encode(),
                 0o644)
        # The cloud agent's environment: the client's setup workflow, generated from what the
        # target already declares, never from a client branch in the deploy.
        _add(tree, translate.COPILOT_SETUP,
             translate.copilot_setup_document(_python_file(target), worktree_setup,
                                              runtime).encode("utf-8"), 0o644)

    seeds = {
        "AGENTS.md": _agents_md(target, dirs),
        ".agents/quenching.json": _seed_config(target, profiles or profiles_for(modules)),
    }
    if "github" in (projections or []) and _standards_index(target):
        # The code review's own instruction file: a seed, like AGENTS.md, because the review
        # policy is the repository's; the deploy writes the pointer once and never owns it.
        seeds["REVIEW.md"] = translate.REVIEW_SEED
    if workspace:
        # A client projection, opted in by the repository's own `shared.workspace.vscode`:
        # created only when absent, never listed in the manifest, never drift-checked.
        seeds[".vscode/settings.json"] = workspace_snippet()
        seeds[TASKS_PATH] = tasks_snippet()
    # Written by the deploy, run by nobody but the user: outside `files` (see `deploy.bootstrap`).
    bootstrap_files = deploy_bootstrap.files(source, VERSION, harnesses,
                                             workspace or "github" in (projections or []))
    # The rules every hook engine reads, beside the bodies: constants, the resolved `shared.git`
    # keys and the generated surface `guard-edits` protects.
    _add(tree, deploy_rules.PATH,
         deploy_rules.document(target, generated_surface(tree),
                               seeds[".agents/quenching.json"]).encode("utf-8"))
    hosted = self_hosted(target)
    document = {
        "generator": "cq deploy",
        "version": VERSION,
        "source": "quenching",
        "modules": modules,
        "profiles": profiles or profiles_for(modules),
        "harnesses": harnesses,
        "runtime": runtime,
        "skills": sorted(skill_names),
        "files": {rel: SOURCE_DERIVED if hosted else hashlib.sha256(data).hexdigest()
                  for rel, (data, _mode_) in sorted(tree.items())},
    }
    document["bootstrap"] = sorted(bootstrap_files)
    commit = None if hosted else source_commit(source)
    if commit:
        # What `cq deploy --write` compares with the next source: a source that no longer holds this
        # commit would take back what the target already carries (`cli.regression`).
        document["sourceCommit"] = commit
    if folders:
        # The tracked mirrors of modules outside the selection, kept in step with the source.
        document["mirrors"] = sorted(folders)
    if mcp:
        # The harness files are the user's and merged by `cli`; the manifest names which ones.
        document["mcp"] = mcp
        document["mcpFiles"] = mcpfiles.harness_files(harnesses)
    settings = None
    if "claude" in harnesses:
        # `.claude/settings.json` is the user's file: it is merged by `cli`, never listed in `files`.
        # `attribution` holds the keys this deploy wrote; `cli` replaces it once the merge ran.
        # The hooks' own prefix: never `uv` (`mcpfiles.direct_prefix`), recorded so it does not flap.
        prefix = list(hooks_python or python or claude_settings.PYTHON)
        # A registered `.mcp.json` server is approved by name, so it starts without a prompt.
        settings = {"hooks": claude_settings.desired_entries([*hooks, *project], prefix),
                    "attribution": dict(claude_settings.ATTRIBUTION),
                    "mcpjson": bool(mcp)}
        document["claudeSettings"] = {"hooks": [hook["name"] for hook in [*hooks, *project]],
                                      "attribution": sorted(claude_settings.ATTRIBUTION),
                                      "command": prefix, "mcpjson": bool(mcp),
                                      "permissions": []}
    return {"tree": tree, "seeds": seeds, "manifest": document, "settings": settings,
            "mirrored": sorted(set(mirrored)), "bootstrap": bootstrap_files,
            "sweep": sorted(set(sweep))}

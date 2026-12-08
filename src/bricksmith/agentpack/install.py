"""Install the agent pack into a project, one layout per supported coding-agent harness.

Each harness reads project skills from its own directory and registers MCP servers in its own file. The
install owns the shipped skill directories and the one ``bricksmith`` key of each MCP file: everything else
in a project is read, never rewritten. A plan is computed whole before any write, and a plan holding a
conflict writes nothing.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from bricksmith.agentpack.lint import ROUTER_FILE, shipped_pack
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

SERVER_NAME = "bricksmith"
SERVER_COMMAND = "bricksmith-mcp"

CREATE = "create"
UPDATE = "update"
UNCHANGED = "unchanged"
STALE = "stale"
CONFLICT = "conflict"


@dataclass(frozen=True)
class Harness:
    """Where one harness reads project skills and how it registers an MCP server."""

    name: str
    skills_dir: str
    mcp_file: str
    mcp_format: str  # "json" or "toml"
    container: str  # the key that holds the servers
    project_arg: str = "."

    def entry(self, args: list[str]) -> dict[str, Any]:
        """Return this harness's registration of the server for ``args``."""
        if self.name == "opencode":
            return {"type": "local", "command": [SERVER_COMMAND, *args]}
        if self.name == "vscode":
            return {"type": "stdio", "command": SERVER_COMMAND, "args": args}
        return {"command": SERVER_COMMAND, "args": args}


HARNESSES: dict[str, Harness] = {
    harness.name: harness
    for harness in (
        Harness("claude", ".claude/skills", ".mcp.json", "json", "mcpServers"),
        Harness("opencode", ".opencode/skills", "opencode.json", "json", "mcp"),
        Harness("codex", ".agents/skills", ".codex/config.toml", "toml", "mcp_servers"),
        Harness("vscode", ".github/skills", ".vscode/mcp.json", "json", "servers", "${workspaceFolder}"),
    )
}


@dataclass(frozen=True)
class Action:
    """What the install does to one file of the project (path relative to the project, POSIX)."""

    harness: str
    path: str
    action: str
    detail: str = ""
    content: bytes | None = field(default=None, repr=False, compare=False)

    def to_dict(self) -> dict[str, str]:
        """Return the JSON form."""
        return {"harness": self.harness, "path": self.path, "action": self.action, "detail": self.detail}


@dataclass(frozen=True)
class InstallPlan:
    """The whole install for one project: every file it touches, and whether it was written."""

    project: Path
    harnesses: tuple[Harness, ...]
    actions: tuple[Action, ...]
    mcp: bool
    applied: bool = False

    @property
    def ok(self) -> bool:
        """True when no file conflicts; only an ok plan is ever written."""
        return all(action.action != CONFLICT for action in self.actions)

    @property
    def exit_code(self) -> int:
        """0 for an ok plan, the validation exit code when a file conflicts."""
        return EXIT_OK if self.ok else EXIT_VALIDATION

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form."""
        return {
            "ok": self.ok,
            "applied": self.applied,
            "project": self.project.as_posix(),
            "harnesses": [
                {"name": h.name, "skills_dir": h.skills_dir, "mcp_file": h.mcp_file if self.mcp else None}
                for h in self.harnesses
            ],
            "actions": [action.to_dict() for action in self.actions],
        }

    def to_text(self) -> str:
        """Return one line per file, then a summary."""
        lines = [f"{a.action:<9} {a.path}" + (f"  ({a.detail})" if a.detail else "") for a in self.actions]
        if not self.ok:
            lines.append("conflicts found: nothing was written")
        elif self.applied:
            lines.append("applied")
        else:
            lines.append("preview only: rerun with --apply to write")
        return "\n".join(lines)


def server_args(harness: Harness, *, env: str | None = None, warehouse: str | None = None) -> list[str]:
    """Return the ``bricksmith-mcp`` arguments registered for ``harness``."""
    args = ["--project", harness.project_arg]
    if env:
        args += ["--env", env]
    if warehouse:
        args += ["--warehouse", warehouse]
    return args


def plan_install(
    project: Path,
    harnesses: Sequence[str] | None = None,
    *,
    mcp: bool = True,
    env: str | None = None,
    warehouse: str | None = None,
) -> InstallPlan:
    """Return what installing the pack into ``project`` would do; nothing is written."""
    chosen = tuple(HARNESSES[name] for name in (harnesses or list(HARNESSES)))
    files = _pack_files(shipped_pack())
    actions: list[Action] = []
    for harness in chosen:
        actions += _skill_actions(project, harness, files)
        if mcp:
            entry = harness.entry(server_args(harness, env=env, warehouse=warehouse))
            actions.append(_mcp_action(project, harness, entry))
    return InstallPlan(project, chosen, tuple(actions), mcp)


def apply_install(plan: InstallPlan) -> InstallPlan:
    """Write an ok plan's created and updated files; a plan with a conflict writes nothing."""
    if not plan.ok:
        return plan
    for action in plan.actions:
        if action.action in {CREATE, UPDATE} and action.content is not None:
            target = plan.project / action.path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(action.content)
    return InstallPlan(plan.project, plan.harnesses, plan.actions, plan.mcp, applied=True)


@dataclass(frozen=True)
class Discovered:
    """What a harness would load from a project: its skills and its MCP servers' command lines."""

    skills: tuple[str, ...]
    servers: dict[str, list[str]]


def discover(project: Path, harness: str) -> Discovered:
    """Read the project the way ``harness`` does: skills from its directory, servers from its MCP file."""
    layout = HARNESSES[harness]
    skills_root = project / layout.skills_dir
    skills = tuple(
        sorted(
            router.parent.name
            for router in skills_root.glob(f"*/{ROUTER_FILE}")
            if _frontmatter_name(router) == router.parent.name
        )
    )
    servers: dict[str, list[str]] = {}
    mcp_file = project / layout.mcp_file
    if mcp_file.is_file():
        text = mcp_file.read_text(encoding="utf-8")
        data = tomllib.loads(text) if layout.mcp_format == "toml" else json.loads(text)
        for name, entry in (data.get(layout.container) or {}).items():
            command = entry["command"]
            servers[name] = list(command) if isinstance(command, list) else [command, *entry.get("args", [])]
    return Discovered(skills, servers)


def _pack_files(pack: Path) -> dict[str, tuple[str, bytes]]:
    """Map each pack file (relative POSIX path) to its skill name and bytes."""
    files: dict[str, tuple[str, bytes]] = {}
    for router in sorted(pack.glob(f"*/{ROUTER_FILE}")):
        skill = router.parent
        for path in _files_under(skill):
            files[path.relative_to(pack).as_posix()] = (skill.name, path.read_bytes())
    return files


def _files_under(root: Path) -> Iterable[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts)


def _blocked(project: Path, target: Path) -> str | None:
    """Return why a write to ``target`` would crash or leave ``project``, or ``None`` when it is safe.

    Walks every part from the project down: an existing symlink is never followed, an existing part that is
    not a directory cannot hold what comes after it, and the final part must be absent or a regular file.
    """
    current = project
    parts = target.relative_to(project).parts
    for index, part in enumerate(parts):
        current = current / part
        shown = current.relative_to(project).as_posix()
        if current.is_symlink():
            return f"a symlink stands at {shown}; the install does not follow links"
        if not current.exists():
            return None
        last = index == len(parts) - 1
        if last and not current.is_file():
            return "a directory or special file stands where the pack writes a file"
        if not last and not current.is_dir():
            return f"a file stands at {shown} where a directory is needed"
    return None


def _skill_actions(project: Path, harness: Harness, files: dict[str, tuple[str, bytes]]) -> list[Action]:
    actions: list[Action] = []
    root = project / harness.skills_dir
    blocked_skills: set[str] = set()
    for relative, (skill, content) in files.items():
        target = root / relative
        path = target.relative_to(project).as_posix()
        reason = _blocked(project, target)
        if reason is not None:
            blocked_skills.add(skill)
            actions.append(Action(harness.name, path, CONFLICT, reason))
        elif not target.exists():
            actions.append(Action(harness.name, path, CREATE, content=content))
        elif target.is_file() and target.read_bytes() == content:
            actions.append(Action(harness.name, path, UNCHANGED))
        elif target.is_file():
            actions.append(Action(harness.name, path, UPDATE, content=content))
        else:
            actions.append(Action(harness.name, path, CONFLICT, "a directory stands where the pack writes a file"))
    for skill in sorted({skill for skill, _ in files.values()} - blocked_skills):
        skill_root = root / skill
        if skill_root.is_dir() and _blocked(project, skill_root / ROUTER_FILE) is None:
            for existing in _files_under(skill_root):
                relative = existing.relative_to(root).as_posix()
                if relative not in files:
                    path = existing.relative_to(project).as_posix()
                    actions.append(Action(harness.name, path, STALE, "not in the pack; left in place"))
    return actions


def _mcp_action(project: Path, harness: Harness, entry: dict[str, Any]) -> Action:
    reason = _blocked(project, project / harness.mcp_file)
    if reason is not None:
        return Action(harness.name, harness.mcp_file, CONFLICT, reason)
    return _mcp_registration(project, harness, entry)


def _mcp_registration(project: Path, harness: Harness, entry: dict[str, Any]) -> Action:
    target = project / harness.mcp_file
    path = harness.mcp_file
    if not target.exists():
        content = _render_toml("", entry) if harness.mcp_format == "toml" else _render_json({}, harness, entry)
        return Action(harness.name, path, CREATE, f"registers {SERVER_NAME}", content)
    text = target.read_text(encoding="utf-8")
    try:
        data = tomllib.loads(text) if harness.mcp_format == "toml" else json.loads(text)
    except (tomllib.TOMLDecodeError, json.JSONDecodeError) as error:
        return Action(harness.name, path, CONFLICT, f"does not parse ({error}); edit it by hand")
    if not isinstance(data, dict) or not isinstance(data.get(harness.container, {}), dict):
        return Action(harness.name, path, CONFLICT, f"{harness.container!r} is not an object; edit it by hand")
    current = data.get(harness.container, {}).get(SERVER_NAME)
    if current == entry:
        return Action(harness.name, path, UNCHANGED, f"{SERVER_NAME} registered")
    if harness.mcp_format == "toml":
        return _toml_action(harness, text, entry, current)
    verb = "registers" if current is None else "replaces"
    return Action(harness.name, path, UPDATE, f"{verb} {SERVER_NAME}", _render_json(data, harness, entry))


def _toml_action(harness: Harness, text: str, entry: dict[str, Any], current: object) -> Action:
    """Append the server table as text; a different existing table is the person's to remove (no TOML writer)."""
    table = f"[{harness.container}.{SERVER_NAME}]"
    if current is not None:
        return Action(harness.name, harness.mcp_file, CONFLICT, f"{table} differs; remove the table and rerun")
    rendered = _render_toml(text, entry)
    try:
        tomllib.loads(rendered.decode("utf-8"))
    except tomllib.TOMLDecodeError:
        return Action(harness.name, harness.mcp_file, CONFLICT, f"cannot append {table} to this file; add it by hand")
    return Action(harness.name, harness.mcp_file, UPDATE, f"registers {SERVER_NAME}", rendered)


def _render_json(data: dict[str, Any], harness: Harness, entry: dict[str, Any]) -> bytes:
    merged = dict(data)
    merged[harness.container] = {**merged.get(harness.container, {}), SERVER_NAME: entry}
    return (json.dumps(merged, indent=2) + "\n").encode("utf-8")


def _render_toml(text: str, entry: dict[str, Any]) -> bytes:
    table = (
        f"[mcp_servers.{SERVER_NAME}]\n"
        f"command = {json.dumps(entry['command'])}\n"
        f"args = [{', '.join(json.dumps(arg) for arg in entry['args'])}]\n"
    )
    prefix = text if not text or text.endswith("\n") else text + "\n"
    separator = "\n" if prefix else ""
    return (prefix + separator + table).encode("utf-8")


def _frontmatter_name(router: Path) -> str | None:
    lines = router.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        return None
    for line in lines[1 : lines.index("---", 1)]:
        key, _, value = line.partition(":")
        if key.strip() == "name":
            return value.strip().strip("\"'")
    return None

"""``plan_install`` / ``apply_install`` over temporary projects: preview, ownership, merges and refusals."""

from __future__ import annotations

import json
import tomllib
from typing import TYPE_CHECKING

from bricksmith.agentpack import HARNESSES, apply_install, discover, plan_install, shipped_pack

if TYPE_CHECKING:
    from pathlib import Path

SKILLS = sorted(p.parent.name for p in shipped_pack().glob("*/SKILL.md"))


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_preview_writes_nothing(tmp_path: Path) -> None:
    (tmp_path / "keep.txt").write_text("x", encoding="utf-8")
    before = _tree(tmp_path)
    plan = plan_install(tmp_path)
    assert plan.ok
    assert not plan.applied
    assert {a.action for a in plan.actions} == {"create"}
    assert _tree(tmp_path) == before


def test_apply_writes_every_harness_and_a_second_apply_is_unchanged(tmp_path: Path) -> None:
    applied = apply_install(plan_install(tmp_path))
    assert applied.applied
    for name in HARNESSES:
        found = discover(tmp_path, name)
        assert list(found.skills) == SKILLS
        assert found.servers["bricksmith"][0] == "bricksmith-mcp"
    again = plan_install(tmp_path)
    assert {a.action for a in again.actions} == {"unchanged"}


def test_json_merge_keeps_foreign_servers_and_replaces_ours(tmp_path: Path) -> None:
    foreign = {"command": "other-server", "args": []}
    old = {"command": "bricksmith-mcp", "args": ["--project", "elsewhere"]}
    (tmp_path / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"other": foreign, "bricksmith": old}, "extra": 1}), encoding="utf-8"
    )
    plan = plan_install(tmp_path, ["claude"], warehouse="wh-demo")
    mcp = next(a for a in plan.actions if a.path == ".mcp.json")
    assert (mcp.action, mcp.detail) == ("update", "replaces bricksmith")
    apply_install(plan)
    data = json.loads((tmp_path / ".mcp.json").read_text(encoding="utf-8"))
    assert data["extra"] == 1
    assert data["mcpServers"]["other"] == foreign
    assert data["mcpServers"]["bricksmith"] == {
        "command": "bricksmith-mcp",
        "args": ["--project", ".", "--warehouse", "wh-demo"],
    }


def test_invalid_json_conflicts_and_nothing_is_written(tmp_path: Path) -> None:
    (tmp_path / "opencode.json").write_text('{ // a comment\n "mcp": {} }', encoding="utf-8")
    before = _tree(tmp_path)
    plan = apply_install(plan_install(tmp_path))
    assert not plan.ok
    assert not plan.applied
    assert plan.exit_code == 4
    conflict = [a for a in plan.actions if a.action == "conflict"]
    assert [a.path for a in conflict] == ["opencode.json"]
    assert _tree(tmp_path) == before


def test_toml_appends_the_table_and_a_different_table_conflicts(tmp_path: Path) -> None:
    config = tmp_path / ".codex" / "config.toml"
    config.parent.mkdir()
    config.write_text('model = "demo"\n', encoding="utf-8")
    apply_install(plan_install(tmp_path, ["codex"], env="free"))
    data = tomllib.loads(config.read_text(encoding="utf-8"))
    assert data["model"] == "demo"
    assert data["mcp_servers"]["bricksmith"] == {
        "command": "bricksmith-mcp",
        "args": ["--project", ".", "--env", "free"],
    }
    changed = plan_install(tmp_path, ["codex"])
    mcp = next(a for a in changed.actions if a.path == ".codex/config.toml")
    assert mcp.action == "conflict"
    assert not changed.ok


def test_toml_inline_container_conflicts(tmp_path: Path) -> None:
    config = tmp_path / ".codex" / "config.toml"
    config.parent.mkdir()
    config.write_text('mcp_servers = { other = { command = "x" } }\n', encoding="utf-8")
    plan = plan_install(tmp_path, ["codex"])
    assert next(a for a in plan.actions if a.path == ".codex/config.toml").action == "conflict"


def test_edited_skill_is_updated_and_a_foreign_file_is_stale(tmp_path: Path) -> None:
    apply_install(plan_install(tmp_path, ["vscode"], mcp=False))
    router = tmp_path / ".github" / "skills" / "bricksmith-run" / "SKILL.md"
    original = router.read_bytes()
    router.write_text("edited", encoding="utf-8")
    (router.parent / "notes.md").write_text("mine", encoding="utf-8")
    plan = plan_install(tmp_path, ["vscode"], mcp=False)
    by_path = {a.path: a.action for a in plan.actions}
    assert by_path[".github/skills/bricksmith-run/SKILL.md"] == "update"
    assert by_path[".github/skills/bricksmith-run/notes.md"] == "stale"
    assert plan.ok
    apply_install(plan)
    assert router.read_bytes() == original
    assert (router.parent / "notes.md").read_text(encoding="utf-8") == "mine"
    assert plan.to_dict()["harnesses"] == [{"name": "vscode", "skills_dir": ".github/skills", "mcp_file": None}]


def test_vscode_registers_the_workspace_folder(tmp_path: Path) -> None:
    apply_install(plan_install(tmp_path, ["vscode"]))
    data = json.loads((tmp_path / ".vscode" / "mcp.json").read_text(encoding="utf-8"))
    assert data["servers"]["bricksmith"] == {
        "type": "stdio",
        "command": "bricksmith-mcp",
        "args": ["--project", "${workspaceFolder}"],
    }


def test_a_file_where_a_skill_directory_is_needed_conflicts_and_nothing_is_written(tmp_path: Path) -> None:
    blocker = tmp_path / ".opencode" / "skills" / f"bricksmith-{SKILLS[0].removeprefix('bricksmith-')}"
    blocker.parent.mkdir(parents=True)
    blocker.write_text("not a directory", encoding="utf-8")
    before = _tree(tmp_path)
    plan = apply_install(plan_install(tmp_path, ["claude", "opencode"], mcp=False))
    assert not plan.ok
    assert not plan.applied
    assert plan.exit_code == 4
    assert any(
        a.action == "conflict" and a.path.startswith(blocker.relative_to(tmp_path).as_posix()) for a in plan.actions
    )
    assert _tree(tmp_path) == before


def test_a_directory_at_the_mcp_path_is_a_conflict_not_a_crash(tmp_path: Path) -> None:
    (tmp_path / ".mcp.json").mkdir()
    plan = apply_install(plan_install(tmp_path, ["claude"]))
    assert not plan.ok
    assert not plan.applied
    assert [a.path for a in plan.actions if a.action == "conflict"] == [".mcp.json"]
    assert not any((tmp_path / ".claude").rglob("*"))


def test_a_symlinked_skills_directory_is_refused_and_nothing_lands_outside(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    (project / ".claude" / "skills").symlink_to(outside, target_is_directory=True)
    plan = apply_install(plan_install(project, ["claude"], mcp=False))
    assert not plan.ok
    assert not plan.applied
    assert any(a.action == "conflict" and "symlink" in a.detail for a in plan.actions)
    assert list(outside.iterdir()) == []


def test_a_symlink_at_the_mcp_file_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.json"
    target.write_text("{}", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    (project / ".mcp.json").symlink_to(target)
    plan = apply_install(plan_install(project, ["claude"]))
    assert not plan.ok
    assert target.read_text(encoding="utf-8") == "{}"

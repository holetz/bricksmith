"""``agents lint`` over synthetic packs: the JSON payload and the documented exit codes."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK, EXIT_USAGE, EXIT_VALIDATION

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

ROUTER = "---\nname: demo-skill\ndescription: Use for the demo.\n---\n\n# demo-skill\n\n{table}\n"
TABLE = "| Flow | File | Picked when |\n| --- | --- | --- |\n| check | [flows/check.md](flows/check.md) | always |"
FLOW = "# demo: check\n\n## 1. Check\n\nCheck the registry.\n\n```bash\n{command}\n```\n\nDone when: exit 0.\n"


def _pack(root: Path, command: str) -> Path:
    skill = root / "demo-skill"
    (skill / "flows").mkdir(parents=True)
    (skill / "SKILL.md").write_text(ROUTER.format(table=TABLE), encoding="utf-8")
    (skill / "flows" / "check.md").write_text(FLOW.format(command=command), encoding="utf-8")
    return root


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict[str, object]]:
    code = main(["agents", "lint", "--json", *argv])
    return code, json.loads(capsys.readouterr().out)


def test_clean_pack_exits_ok(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, payload = _run(capsys, str(_pack(tmp_path, "bricksmith registry check --json")))
    assert code == EXIT_OK
    assert payload == {"ok": True, "root": tmp_path.as_posix(), "files": 2, "findings": []}


def test_findings_exit_validation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, payload = _run(capsys, str(_pack(tmp_path, "bricksmith registry check")))
    assert code == EXIT_VALIDATION
    assert payload["ok"] is False
    assert payload["findings"] == [
        {
            "code": "AP006",
            "path": "demo-skill/flows/check.md",
            "line": 8,
            "message": "the command lacks --json (machine-readable output)",
        }
    ]


def test_text_output_names_each_finding(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["agents", "lint", str(_pack(tmp_path, "bricksmith nosuch check --json"))])
    out = capsys.readouterr().out
    assert code == EXIT_VALIDATION
    assert "demo-skill/flows/check.md:8: AP005" in out
    assert out.rstrip().endswith("2 file(s), 1 finding(s)")


def test_missing_path_is_a_usage_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["agents", "lint", "--json", str(tmp_path / "absent")])
    assert code == EXIT_USAGE
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "usage_error"


def _install(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict[str, object]]:
    code = main(["agents", "install", "--json", *argv])
    return code, json.loads(capsys.readouterr().out)


def test_install_previews_by_default(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, payload = _install(capsys, "--project", str(tmp_path), "--harness", "claude")
    assert code == EXIT_OK
    assert payload["ok"] is True
    assert payload["applied"] is False
    assert payload["harnesses"] == [{"name": "claude", "skills_dir": ".claude/skills", "mcp_file": ".mcp.json"}]
    assert not any(tmp_path.iterdir())


def test_install_apply_writes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, payload = _install(capsys, "--project", str(tmp_path), "--harness", "codex", "--no-mcp", "--apply")
    assert code == EXIT_OK
    assert payload["applied"] is True
    assert (tmp_path / ".agents" / "skills" / "bricksmith-run" / "SKILL.md").is_file()
    assert not (tmp_path / ".codex").exists()


def test_install_conflict_exits_validation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / ".mcp.json").write_text("not json", encoding="utf-8")
    code, payload = _install(capsys, "--project", str(tmp_path), "--harness", "claude", "--apply")
    assert code == EXIT_VALIDATION
    assert payload["applied"] is False
    assert not (tmp_path / ".claude").exists()


def test_install_missing_project_is_usage(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["agents", "install", "--project", str(tmp_path / "absent")]) == EXIT_USAGE
    capsys.readouterr()

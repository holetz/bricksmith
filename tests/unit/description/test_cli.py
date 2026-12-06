"""``bricksmith project export | check | schema`` on a synthetic project; offline."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING

from bricksmith.cli.groups import GROUPS
from bricksmith.cli.main import main
from bricksmith.description import description_schema, load_description
from bricksmith.errors import EXIT_OK, EXIT_USAGE, EXIT_VALIDATION

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

TASKS = """
from bricksmith.tasks import Task

class Source(Task):
    outputs = "source"
    def run(self, ctx): ...

class Sink(Task):
    outputs = "sink"
    reads = "source"
    def run(self, ctx): ...
"""


def project(root: Path) -> Path:
    path = root / "catalogs/main/demo/flow.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(TASKS), encoding="utf-8")
    (root / "bricksmith.toml").write_text('[jobs.daily]\nselect = ["main.demo.*"]\n', encoding="utf-8")
    return root


def test_the_group_is_registered() -> None:
    assert "bricksmith.description.cli" in GROUPS


def test_export_to_stdout_and_to_a_file_then_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = project(tmp_path / "p")
    assert main(["project", "export", "--project", str(root)]) == EXIT_OK
    printed = capsys.readouterr().out
    description = load_description(printed)
    assert [task.id for task in description.tasks] == ["main.demo.sink", "main.demo.source"]
    assert description.jobs[0].tasks == ("main.demo.sink", "main.demo.source")

    durations = tmp_path / "durations.json"
    durations.write_text(json.dumps({"main.demo.source": 5}), encoding="utf-8")
    output = tmp_path / "project.json"
    argv = ["project", "export", "--project", str(root), "--output", str(output), "--durations", str(durations)]
    assert main([*argv, "--json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out) == {"edges": 1, "jobs": 1, "path": str(output), "tasks": 2}
    assert load_description(output).task("main.demo.source").duration_seconds == 5.0

    assert main(["project", "check", str(output)]) == EXIT_OK
    assert "valid; 2 tasks" in capsys.readouterr().out


def test_check_refuses_an_unknown_version(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "future.json"
    path.write_text(json.dumps({"format": "bricksmith.project-description", "version": 7}), encoding="utf-8")
    assert main(["project", "check", str(path), "--json"]) == EXIT_VALIDATION
    error = json.loads(capsys.readouterr().err)["error"]
    assert "unsupported project description version 7; supported: 1, 2" in error["message"]


def test_bad_durations_are_a_usage_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = project(tmp_path / "p")
    durations = tmp_path / "durations.json"
    durations.write_text("[1, 2]", encoding="utf-8")
    assert main(["project", "export", "--project", str(root), "--durations", str(durations)]) == EXIT_USAGE
    assert "JSON object" in capsys.readouterr().err


def test_schema_prints_the_published_schema(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["project", "schema"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out) == description_schema()

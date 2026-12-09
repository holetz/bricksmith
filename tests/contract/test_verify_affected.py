"""The worker gate runs lint and types in full and pytest on the affected tests, falling back to the full suite."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(shutil.which("sh") is None or shutil.which("python3") is None, reason="needs sh")

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "verify_affected.sh"

#: A stand-in ``uv`` that logs its arguments and answers the selector call from the environment.
FAKE_UV = """#!/bin/sh
echo "$*" >> "$FAKE_UV_LOG"
if [ "$1 $2 $3" = "run bricksmith tasks" ]; then
  cat "$FAKE_REPORT"
  exit "${FAKE_SELECTOR_EXIT:-0}"
fi
if [ "$2" = pytest ]; then
  exit "${FAKE_PYTEST_EXIT:-0}"
fi
exit 0
"""


@dataclass(frozen=True)
class Run:
    code: int
    commands: list[str]
    stderr: str


def _run(tmp_path: Path, report: object, *, selector_exit: int = 0, env: dict[str, str] | None = None) -> Run:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    gate = scripts / "verify_affected.sh"
    shutil.copy(SCRIPT, gate)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    uv.write_text(FAKE_UV, encoding="utf-8")
    uv.chmod(uv.stat().st_mode | stat.S_IXUSR)
    report_file = tmp_path / "report.json"
    report_file.write_text(report if isinstance(report, str) else json.dumps(report), encoding="utf-8")
    log = tmp_path / "uv.log"
    log.touch()
    environment = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "BRICKSMITH_SKIP_BROWSER_TESTS": "1",
        "FAKE_UV_LOG": str(log),
        "FAKE_REPORT": str(report_file),
        "FAKE_SELECTOR_EXIT": str(selector_exit),
        **(env or {}),
    }
    for name in ("BRICKSMITH_VERIFY_BASE", "BRICKSMITH_VERIFY_FULL"):
        if name not in (env or {}):
            environment.pop(name, None)
    done = subprocess.run(["sh", str(gate)], env=environment, capture_output=True, text=True, check=False)
    return Run(done.returncode, log.read_text(encoding="utf-8").splitlines(), done.stderr)


def _report(
    *, tests: list[str], changed: list[str], everything: bool = False, reasons: list[str] | None = None
) -> dict[str, object]:
    return {"tests": tests, "changed": changed, "everything": everything, "reasons": reasons or []}


LINT_AND_TYPES = ["run ruff check", "run ruff format --check", "run pyright"]


def test_runs_pytest_on_the_affected_files_after_lint_and_types(tmp_path: Path) -> None:
    run = _run(tmp_path, _report(tests=["tests/unit/a.py", "tests/unit/b.py"], changed=["src/bricksmith/x.py"]))
    assert run.code == 0
    assert run.commands[:3] == LINT_AND_TYPES
    assert run.commands[3] == "run bricksmith tasks affected --base origin/main --json"
    assert run.commands[4] == "run pytest tests/unit/a.py tests/unit/b.py"
    assert "mode=affected against origin/main — 2 affected test files" in run.stderr
    assert "not the merge evidence" in run.stderr


def test_the_base_ref_is_overridable(tmp_path: Path) -> None:
    run = _run(
        tmp_path,
        _report(tests=["tests/unit/a.py"], changed=["src/bricksmith/x.py"]),
        env={"BRICKSMITH_VERIFY_BASE": "origin/release"},
    )
    assert "tasks affected --base origin/release --json" in run.commands[3]
    assert "against origin/release" in run.stderr


def test_everything_selected_runs_the_full_suite_and_names_why(tmp_path: Path) -> None:
    run = _run(
        tmp_path,
        _report(tests=["tests/unit/a.py"], changed=["pyproject.toml"], everything=True, reasons=["pyproject.toml"]),
    )
    assert run.commands[4:] == ["run pytest"]
    assert "mode=full" in run.stderr
    assert "selected everything (pyproject.toml)" in run.stderr
    assert "ran the full suite" in run.stderr


def test_selector_failure_runs_the_full_suite(tmp_path: Path) -> None:
    run = _run(tmp_path, "", selector_exit=2)
    assert run.commands[4:] == ["run pytest"]
    assert "the selector failed against origin/main" in run.stderr


@pytest.mark.parametrize("output", ["not json", "{}", "[]"])
def test_unreadable_selector_output_runs_the_full_suite(tmp_path: Path, output: str) -> None:
    run = _run(tmp_path, output)
    assert run.commands[4:] == ["run pytest"]
    assert "the selector output could not be read" in run.stderr


def test_no_test_for_a_changed_python_file_runs_the_full_suite(tmp_path: Path) -> None:
    run = _run(tmp_path, _report(tests=[], changed=["docs/a.md", "src/bricksmith/x.py"]))
    assert run.commands[4:] == ["run pytest"]
    assert "returned no test for a changed Python file" in run.stderr


def test_no_python_change_and_no_test_skips_pytest_but_keeps_lint_and_types(tmp_path: Path) -> None:
    run = _run(tmp_path, _report(tests=[], changed=["docs/a.md"]))
    assert run.code == 0
    assert run.commands[:3] == LINT_AND_TYPES
    assert not any(command.startswith("run pytest") for command in run.commands)
    assert "mode=none" in run.stderr
    assert "pytest skipped; lint and types ran in full" in run.stderr


def test_the_override_runs_the_full_suite_without_asking_the_selector(tmp_path: Path) -> None:
    run = _run(tmp_path, _report(tests=["tests/unit/a.py"], changed=["x.py"]), env={"BRICKSMITH_VERIFY_FULL": "1"})
    assert run.commands == [*LINT_AND_TYPES, "run pytest"]
    assert "forced by BRICKSMITH_VERIFY_FULL=1" in run.stderr


def test_a_failing_pytest_fails_the_gate(tmp_path: Path) -> None:
    run = _run(
        tmp_path,
        _report(tests=["tests/unit/a.py"], changed=["x.py"]),
        env={"FAKE_PYTEST_EXIT": "1"},
    )
    assert run.code != 0
    assert "not the merge evidence" not in run.stderr

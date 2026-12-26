"""The worker gate runs lint and types in full and pytest on the affected tests, falling back to the full suite."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(shutil.which("sh") is None or shutil.which("python3") is None, reason="needs sh")

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "verify_affected.sh"
#: The script's own limit and exit status, read from it so the tests follow the named constants.
CONSTANTS = dict(
    re.findall(
        r"^(MAX_TEST_FILES|BROWSER_FILE_WEIGHT|LAUNCHER_FILE_WEIGHT|CI_ONLY_EXIT)=(\d+)$",
        SCRIPT.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
)
MAX, CI_ONLY = int(CONSTANTS["MAX_TEST_FILES"]), int(CONSTANTS["CI_ONLY_EXIT"])
BROWSER = int(CONSTANTS["BROWSER_FILE_WEIGHT"])
LAUNCHER = int(CONSTANTS["LAUNCHER_FILE_WEIGHT"])

#: A stand-in ``uv`` that logs its arguments and answers the selector call from the environment.
FAKE_UV = """#!/bin/sh
echo "$*" >> "$FAKE_UV_LOG"
for argument in "$@"; do echo "[$argument]"; done >> "$FAKE_UV_LOG.args"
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


def _write(root: Path, path: str, text: str = "") -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _run(tmp_path: Path, report: object, *, selector_exit: int = 0, env: dict[str, str] | None = None) -> Run:
    scripts = tmp_path / "scripts"
    scripts.mkdir(exist_ok=True)
    gate = scripts / "verify_affected.sh"
    shutil.copy(SCRIPT, gate)
    shutil.copy(SCRIPT.with_name("launcher_tests.py"), scripts)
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


def _runs(run: Run) -> list[str]:
    return [command for command in run.commands if command.startswith("run pytest")]


def _project(tmp_path: Path) -> list[str]:
    """A changed module, a test naming it, a changed test and enough unrelated tests to pass the limit."""
    _write(tmp_path, "src/pkg/sub/mod.py")
    _write(tmp_path, "tests/test_near.py", "from pkg.sub import mod\n")
    _write(tmp_path, "tests/test_changed.py")
    others = [f"tests/test_far_{number}.py" for number in range(MAX)]
    for path in others:
        _write(tmp_path, path, "import pkg.sub.module_two\n")
    return ["tests/test_near.py", "tests/test_changed.py", *others]


CHANGED = ["src/pkg/sub/mod.py", "tests/test_changed.py", "tests/test_deleted.py"]


def test_more_files_than_the_limit_runs_the_changed_files_tests_and_exits_apart(tmp_path: Path) -> None:
    tests = _project(tmp_path)
    run = _run(tmp_path, _report(tests=tests, changed=CHANGED))
    assert run.code == CI_ONLY
    assert _runs(run) == ["run pytest tests/test_changed.py tests/test_near.py"]
    lines = [line for line in run.stderr.splitlines() if "mode=ci" in line]
    assert f"{len(tests)} affected test files count as {len(tests)}, more than {MAX}" in lines[0]
    assert "belongs to the pull request CI" in lines[0]
    assert "not the merge evidence" not in run.stderr


def test_the_limit_itself_still_runs_every_selected_file(tmp_path: Path) -> None:
    tests = _project(tmp_path)[:MAX]
    run = _run(tmp_path, _report(tests=tests, changed=CHANGED))
    assert run.code == 0
    assert _runs(run) == ["run pytest " + " ".join(tests)]


@pytest.mark.parametrize("extra", [0, 1])
def test_a_browser_file_counts_for_more_than_one(tmp_path: Path, extra: int) -> None:
    tests = [f"tests/browser/test_{number}.py" for number in range(MAX // BROWSER + extra)]
    run = _run(tmp_path, _report(tests=tests, changed=["docs/a.md"]))
    assert run.code == (CI_ONLY if extra else 0)
    assert bool(_runs(run)) is not bool(extra)


#: A helper that builds the path of the project's launcher, and a test file that asks for its fixture.
HELPER = """from pathlib import Path
import pytest

CQ = Path(__file__).parents[2] / ".agents" / "quenching" / "bin" / "cq"

@pytest.fixture
def store():
    return CQ
"""
USES = "from tests.fixtures.store import store\n\ndef test_x(store):\n    pass\n"
#: Names the launcher in a comment and in a text, and starts nothing.
MENTIONS = "# .agents/quenching/bin/cq, fixture store\ndef test_x():\n    assert 'quenching/bin/cq CQ store'\n"


def _launcher_project(tmp_path: Path, count: int, *, browsers: int = 0, text: str = USES) -> list[str]:
    _write(tmp_path, "tests/fixtures/store.py", HELPER)
    tests = [f"tests/unit/test_launch_{number}.py" for number in range(count)]
    for path in tests:
        _write(tmp_path, path, text)
    return tests + [f"tests/unit/browser/test_{number}.py" for number in range(browsers)]


@pytest.mark.parametrize(
    ("launchers", "browsers", "runs"),
    [
        (1, 0, True),
        (MAX // LAUNCHER, 0, True),
        (MAX // LAUNCHER + 1, 0, False),
        (MAX // LAUNCHER, (MAX % LAUNCHER) // BROWSER, True),
        (MAX // LAUNCHER, (MAX % LAUNCHER) // BROWSER + 1, False),
    ],
)
def test_a_launcher_file_counts_for_more_than_one(tmp_path: Path, launchers: int, browsers: int, *, runs: bool) -> None:
    tests = _launcher_project(tmp_path, launchers, browsers=browsers)
    run = _run(tmp_path, _report(tests=tests, changed=["docs/a.md"]))
    assert run.code == (0 if runs else CI_ONLY)
    assert bool(_runs(run)) is runs
    if not runs:
        counted = launchers * LAUNCHER + browsers * BROWSER
        assert f"{len(tests)} affected test files count as {counted}, more than {MAX}" in run.stderr
        assert "not a pass" in run.stderr


def test_the_changed_launcher_files_that_do_not_fit_are_left_to_ci_and_counted(tmp_path: Path) -> None:
    tests = _launcher_project(tmp_path, MAX // LAUNCHER + 2)
    run = _run(tmp_path, _report(tests=tests, changed=tests))
    assert run.code == CI_ONLY
    assert _runs(run) == ["run pytest " + " ".join(tests[: MAX // LAUNCHER])]
    assert f"running {MAX // LAUNCHER} of {len(tests)} test file(s) of the changed files" in run.stderr


def test_a_file_that_only_names_the_launcher_counts_as_one(tmp_path: Path) -> None:
    tests = _launcher_project(tmp_path, MAX // LAUNCHER + 1, text=MENTIONS)
    run = _run(tmp_path, _report(tests=tests, changed=["docs/a.md"]))
    assert run.code == 0
    assert _runs(run) == ["run pytest " + " ".join(tests)]


@pytest.mark.parametrize("over", [False, True])
def test_a_failing_test_keeps_pytests_own_status(tmp_path: Path, *, over: bool) -> None:
    tests = _project(tmp_path) if over else ["tests/test_near.py"]
    if not over:
        _write(tmp_path, "tests/test_near.py")
    run = _run(tmp_path, _report(tests=tests, changed=CHANGED), env={"FAKE_PYTEST_EXIT": "1"})
    assert run.code == 1


def test_everything_selected_is_left_to_ci_and_names_why(tmp_path: Path) -> None:
    tests = _project(tmp_path)
    run = _run(tmp_path, _report(tests=tests, changed=["conftest.py"], everything=True, reasons=["conftest.py"]))
    assert run.code == CI_ONLY
    assert _runs(run) == []
    assert "selected everything (conftest.py)" in run.stderr
    assert "no test of the changed files" in run.stderr


@pytest.mark.parametrize(
    ("output", "exit_code", "why"),
    [
        ("", 2, "the selector failed against origin/main"),
        ("not json", 0, "the selector output could not be read"),
        ("{}", 0, "the selector output could not be read"),
        ("[]", 0, "the selector output could not be read"),
    ],
)
def test_no_readable_selection_runs_the_changed_tests_git_names(
    tmp_path: Path, output: str, exit_code: int, why: str
) -> None:
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "base"], ["branch", "base"]):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=tmp_path, check=True)
    _write(tmp_path, "tests/test_a b.py")
    run = _run(tmp_path, output, selector_exit=exit_code, env={"BRICKSMITH_VERIFY_BASE": "base"})
    assert run.code == CI_ONLY
    assert _runs(run) == ["run pytest tests/test_a b.py"]
    assert why.replace("origin/main", "base") in run.stderr


def test_a_base_git_cannot_read_is_not_said_to_have_no_test(tmp_path: Path) -> None:
    run = _run(tmp_path, "", selector_exit=4, env={"BRICKSMITH_VERIFY_BASE": "missing"})
    assert run.code == CI_ONLY
    assert "the changed files could not be read, so no test runs" in run.stderr


def test_more_tests_of_the_changed_files_than_the_limit_are_counted(tmp_path: Path) -> None:
    tests = _project(tmp_path)
    for path in tests:
        _write(tmp_path, path, "import pkg.sub.mod\n")
    run = _run(tmp_path, _report(tests=tests, changed=["src/pkg/sub/mod.py"]))
    assert run.code == CI_ONLY
    assert _runs(run) == []
    assert f"running 0 of {len(tests)} test file(s)" in run.stderr


def test_no_test_for_a_changed_python_file_is_left_to_ci(tmp_path: Path) -> None:
    run = _run(tmp_path, _report(tests=[], changed=["docs/a.md", "src/bricksmith/x.py"]))
    assert run.code == CI_ONLY
    assert _runs(run) == []
    assert "returned no test for a changed Python file" in run.stderr


def test_a_test_path_with_a_space_stays_one_argument(tmp_path: Path) -> None:
    run = _run(tmp_path, _report(tests=["tests/test_a b.py"], changed=["tests/test_a b.py"]))
    assert run.code == 0
    log = tmp_path / "uv.log"
    assert "run pytest tests/test_a b.py" in log.read_text(encoding="utf-8")
    assert "[tests/test_a b.py]" in (tmp_path / "uv.log.args").read_text(encoding="utf-8")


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

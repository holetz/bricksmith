"""``run simulate``, ``run engine-routing`` and ``ops calibrate`` name a file they cannot read and why, with exit 2."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_USAGE, EXIT_VALIDATION
from tests.unit.execution.test_simulate import Recorder

if TYPE_CHECKING:
    from pathlib import Path

CONTENT = "invented-content-9f3a"


def _log(folder: Path) -> Path:
    log = folder / "log.jsonl"
    # the two slice runs engine-routing measures, and the run it replays
    runs = [Recorder(run, "f").started().task("t", 0, 10).finished(10) for run in ("a", "b", "r1")]
    log.write_text("".join(f"{line}\n" for run in runs for line in run.lines), "utf-8")
    return log


def _commands(log: Path, plan: Path) -> dict[str, list[str]]:
    routing = ["--standard-run", "a", "--accelerated-run", "b", "--engine-class", "fast", "--factor", "2"]
    return {
        "simulate": ["run", "simulate", "--log", str(log), "--plan", str(plan), "--run", "r1"],
        "engine-routing": [
            "run", "engine-routing", "--log", str(log), "--plan", str(plan), "--run", "r1", "--ceiling", "5",
            "--rate", "1", *routing,
        ],
        "calibrate": ["ops", "calibrate", "--log", str(log), "--plan", str(plan)],
    }  # fmt: skip


def _bad(folder: Path, kind: str) -> tuple[Path, str]:
    path = folder / f"{kind}.txt"
    if kind == "missing":
        return path, "No such file or directory"
    if kind == "directory":
        path.mkdir()
        return path, "Is a directory"
    if kind == "binary":
        path.write_bytes(CONTENT.encode() + b"\xff\xfe")
        return path, "it is not UTF-8 text"
    path.write_text(CONTENT, "utf-8")
    path.chmod(0)
    if os.access(path, os.R_OK):
        pytest.skip("this user opens a file without permission (root)")
    return path, "Permission denied"


@pytest.mark.parametrize("command", ["simulate", "engine-routing", "calibrate"])
@pytest.mark.parametrize(
    ("which", "kind"),
    [  # a missing log is not here: it reads as a log with no runs, as before
        (which, kind)
        for which in ("log", "plan")
        for kind in ("missing", "directory", "no-permission", "binary")
        if (which, kind) != ("log", "missing")
    ],
)
def test_a_file_that_cannot_be_read_is_named_with_the_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str, which: str, kind: str
) -> None:
    bad, reason = _bad(tmp_path, kind)
    log = bad if which == "log" else _log(tmp_path)
    plan = bad if which == "plan" else tmp_path / "unused.json"
    args = _commands(log, plan)[command]
    code = main([*args, "--json"])
    error = capsys.readouterr().err
    assert code == EXIT_USAGE, error
    assert json.loads(error)["error"]["message"] == f"cannot read {bad}: {reason}"
    assert CONTENT not in error


def test_a_missing_log_and_a_plan_that_is_not_json_answer_as_before(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "none.jsonl"
    assert main(["run", "simulate", "--log", str(missing), "--plan", "p.json"]) == EXIT_USAGE
    assert f"no run recorded in {missing}" in capsys.readouterr().err
    plan = tmp_path / "plan.json"
    plan.write_text("{", "utf-8")
    assert main(["ops", "calibrate", "--log", str(_log(tmp_path)), "--plan", str(plan)]) == EXIT_VALIDATION
    assert "plan_error" in capsys.readouterr().err

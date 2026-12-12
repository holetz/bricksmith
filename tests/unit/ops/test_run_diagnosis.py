"""Run diagnosis over a fake Jobs API: failed tasks, cleaned traces, path rewrite, task run ids and refusals."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from bricksmith.errors import ValidationError
from bricksmith.ops.runs import clean_text, diagnose_run, relativize_paths, strip_ansi, tail

NS = SimpleNamespace
TRACE = (
    "\x1b[0;31m---------------------------------------\x1b[0m\n"
    '\x1b[0;31mValueError\x1b[0m  File "/Workspace/Users/someone@example.com/.bundle/demo/dev/files/src/pkg/job.py", '
    "line 7, in main\n"
    "ValueError: bad input password=hunter2\n"
)


def state(life: str, result: str | None, message: str = "") -> NS:
    return NS(life_cycle_state=NS(value=life), result_state=NS(value=result) if result else None, state_message=message)


class FakeJobs:
    def __init__(self, runs: dict[int, NS], outputs: dict[int, NS | Exception]) -> None:
        self.runs, self.outputs, self.calls = runs, outputs, []

    def get_run(self, run_id: int) -> NS:
        self.calls.append(("get_run", run_id))
        if run_id not in self.runs:
            msg = "no such run"
            raise RuntimeError(msg)
        return self.runs[run_id]

    def get_run_output(self, run_id: int) -> NS:
        self.calls.append(("get_run_output", run_id))
        out = self.outputs[run_id]
        if isinstance(out, Exception):
            raise out
        return out


def workspace(runs: dict[int, NS], outputs: dict[int, NS | Exception]) -> Any:  # noqa: ANN401
    return NS(jobs=FakeJobs(runs, outputs))


def job_run() -> dict[int, NS]:
    tasks = [
        NS(task_key="ingest", run_id=11, state=state("TERMINATED", "SUCCESS")),
        NS(task_key="train", run_id=12, state=state("TERMINATED", "FAILED", "Task failed")),
        NS(task_key="score", run_id=13, state=state("INTERNAL_ERROR", "FAILED")),
    ]
    return {10: NS(run_id=10, job_id=3, state=state("TERMINATED", "FAILED", "1 task failed"), tasks=tasks,
                   run_page_url="https://example.invalid/run/10")}  # fmt: skip


def test_strip_ansi_and_paths_and_tail() -> None:
    assert strip_ansi("\x1b[1;31mred\x1b[0m plain") == "red plain"
    assert relativize_paths("at /Workspace/Users/a@b.c/.bundle/x/dev/files/src/p/m.py ok") == "at src/p/m.py ok"
    assert relativize_paths("/Workspace/Users/a@b.c/notebook") == "a@b.c/notebook"[-len("a@b.c/notebook") :]
    assert tail("a\n\nb\nc\n", 2) == "b\nc"
    assert "hunter2" not in clean_text("password=hunter2")


def test_job_run_reports_each_failed_task_only() -> None:
    outputs = {12: NS(error="ValueError: boom", error_trace=TRACE, logs=None), 13: RuntimeError("expired")}
    ws = workspace(job_run(), outputs)
    found = diagnose_run(ws, 10)
    assert found.state == "failed"
    assert [t.task_key for t in found.tasks] == ["train", "score"]
    train, score = found.tasks
    assert "\x1b" not in train.traceback
    assert "src/pkg/job.py" in train.traceback
    assert "someone@example.com" not in train.traceback
    assert "hunter2" not in train.traceback
    assert train.message == "ValueError: boom"
    assert score.message.startswith("output unavailable")
    assert ("get_run_output", 11) not in ws.jobs.calls
    text = found.to_text()
    assert "run 10: failed" in text
    assert "task train" in text
    data = json.loads(json.dumps(found.to_dict()))
    assert data["failed_tasks"][0]["task_key"] == "train"
    assert data["job_id"] == 3


def test_traceback_keeps_only_the_end() -> None:
    trace = "\n".join(f"line {n}" for n in range(100))
    runs = {5: NS(run_id=5, job_id=1, state=state("TERMINATED", "FAILED"), tasks=[
        NS(task_key="t", run_id=6, state=state("TERMINATED", "FAILED"))])}  # fmt: skip
    found = diagnose_run(workspace(runs, {6: NS(error="", error_trace=trace, logs="")}), 5)
    lines = found.tasks[0].traceback.splitlines()
    assert lines[-1] == "line 99"
    assert len(lines) == 12


def test_task_run_id_is_diagnosed_as_one_task() -> None:
    run = NS(run_id=21, job_id=3, state=state("TERMINATED", "FAILED"), tasks=[], task=NS(task_key="train"),
             run_page_url="")  # fmt: skip
    found = diagnose_run(workspace({21: run}, {21: NS(error="E", error_trace="x\ny", logs="")}), 21)
    assert [t.task_key for t in found.tasks] == ["train"]
    assert found.tasks[0].traceback == "x\ny"


def test_a_good_run_has_nothing_to_diagnose() -> None:
    run = NS(run_id=1, job_id=2, state=state("TERMINATED", "SUCCESS"), tasks=[])
    found = diagnose_run(workspace({1: run}, {}), 1)
    assert found.state == "succeeded"
    assert found.tasks == ()
    assert "nothing to diagnose" in found.to_text()


def test_unreadable_or_invalid_run_ids_are_refused() -> None:
    with pytest.raises(ValidationError, match="cannot read run 9"):
        diagnose_run(workspace({}, {}), 9)
    with pytest.raises(ValidationError, match="positive"):
        diagnose_run(workspace({}, {}), 0)


def _cli(monkeypatch: pytest.MonkeyPatch, ws: Any) -> Any:  # noqa: ANN401
    from bricksmith.cli.main import main  # noqa: PLC0415

    monkeypatch.setattr("bricksmith.ops.cli.default_workspace", lambda _a: ws)
    return main


def test_cli_run_id_prints_text_and_json(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    ws = workspace(job_run(), {12: NS(error="boom", error_trace=TRACE, logs=""), 13: RuntimeError("x")})
    main = _cli(monkeypatch, ws)
    assert main(["--env", "free", "--profile", "p", "ops", "diagnose", "--run-id", "10"]) == 0
    assert "task train" in capsys.readouterr().out
    assert main(["--json", "--env", "free", "--profile", "p", "ops", "diagnose", "--run-id", "10"]) == 0
    assert json.loads(capsys.readouterr().out)["failed_tasks"][0]["task_key"] == "train"


def test_cli_failed_run_without_a_failed_task_exits_4(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ok = NS(task_key="ingest", run_id=31, state=state("TERMINATED", "SUCCESS"))
    run = NS(run_id=30, job_id=3, state=state("INTERNAL_ERROR", "FAILED", "setup failed"), tasks=[ok], run_page_url="")
    main = _cli(monkeypatch, workspace({30: run}, {}))
    assert main(["--env", "free", "--profile", "p", "ops", "diagnose", "--run-id", "30"]) == 4
    assert "no failed task found" in capsys.readouterr().out


def test_cli_run_id_refusals(monkeypatch: pytest.MonkeyPatch) -> None:
    main = _cli(monkeypatch, workspace({}, {}))
    base = ["--env", "free", "--profile", "p", "ops", "diagnose"]
    assert main([*base, "--run-id", "10", "--task", "x"]) == 2
    assert main([*base]) == 2
    assert main([*base, "--run-id", "99"]) != 0


def test_a_retried_task_is_reported_once_with_its_last_attempt() -> None:
    first = NS(task_key="t", run_id=1, attempt_number=0, state=state("TERMINATED", "FAILED"))
    retry = NS(task_key="t", run_id=2, attempt_number=1, state=state("TERMINATED", "FAILED"))
    healed = NS(task_key="u", run_id=3, attempt_number=0, state=state("TERMINATED", "FAILED"))
    ok = NS(task_key="u", run_id=4, attempt_number=1, state=state("TERMINATED", "SUCCESS"))
    run = NS(run_id=9, job_id=1, state=state("TERMINATED", "FAILED"), tasks=[first, retry, healed, ok])
    ws = workspace({9: run}, {2: NS(error="E2", error_trace="", logs="")})
    found = diagnose_run(ws, 9)
    assert [(t.task_key, t.run_id) for t in found.tasks] == [("t", 2)]

"""The local-Spark check fails on a failure, a skip and an empty selection, and passes only on a clean full run."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING, Any

import local_spark_check

if TYPE_CHECKING:
    import pytest


def _run_with(monkeypatch: pytest.MonkeyPatch, *, code: int, stdout: str) -> list[list[str]]:
    commands: list[list[str]] = []

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:  # noqa: ANN401
        commands.append(command)
        assert kwargs["env"]["BRICKSMITH_REQUIRE_LOCAL_SPARK"] == "true"
        return subprocess.CompletedProcess(command, code, stdout, "")

    monkeypatch.setattr(local_spark_check.subprocess, "run", run)
    return commands


def test_a_clean_run_of_the_parity_tests_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    commands = _run_with(monkeypatch, code=0, stdout="7 passed in 1.0s\n")
    assert local_spark_check.main([]) == 0
    assert commands[0][-len(local_spark_check.TESTS) :] == list(local_spark_check.TESTS)
    assert commands[1][-len(local_spark_check.DELTA_TESTS) :] == list(local_spark_check.DELTA_TESTS)
    assert len(commands) == 2


def test_a_failure_of_the_delta_tests_fails_the_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    codes = iter([0, 1])
    monkeypatch.setattr(local_spark_check, "_check", lambda _tests: next(codes))
    assert local_spark_check.main([]) == 1


def test_a_skip_or_an_empty_selection_fails_the_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    _run_with(monkeypatch, code=0, stdout="6 passed, 1 skipped in 1.0s\n")
    assert local_spark_check.main([]) == 1
    _run_with(monkeypatch, code=0, stdout="no tests ran\n")
    assert local_spark_check.main([]) == 1


def test_a_failing_run_returns_its_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    _run_with(monkeypatch, code=3, stdout="1 failed\n")
    assert local_spark_check.main(["tests/unit/x.py"]) == 3


def _warm_with(monkeypatch: pytest.MonkeyPatch, outcomes: list[int | None]) -> tuple[list[list[str]], list[float]]:
    """Fake the warm-up attempts: each outcome is an exit code, or ``None`` for a timeout."""
    commands: list[list[str]] = []
    sleeps: list[float] = []

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:  # noqa: ANN401
        commands.append(command)
        assert kwargs["env"]["SPARK_LOCAL_IP"] == "127.0.0.1"
        code = outcomes[len(commands) - 1]
        if code is None:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return subprocess.CompletedProcess(command, code, "", f"ivy error {len(commands)}")

    monkeypatch.setattr(local_spark_check.subprocess, "run", run)
    monkeypatch.setattr(local_spark_check.time, "sleep", sleeps.append)
    return commands, sleeps


def test_the_warm_up_resolves_delta_once_in_the_checks_own_isolated_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands, sleeps = _warm_with(monkeypatch, [0])
    assert local_spark_check.main(["--warm"]) == 0
    assert sleeps == []
    (command,) = commands
    assert command[:3] == ["uv", "run", "--isolated"]
    pins = [command[i + 1] for i, arg in enumerate(command) if arg == "--with"]
    assert pins == [local_spark_check.PYSPARK, local_spark_check.DELTA, local_spark_check.MLFLOW]
    assert command[-3:-1] == ["python", "-c"]
    assert "configure_spark_with_delta_pip" in command[-1]
    # The parity tests run in the very same environment, so the warm cache is the one they read.
    test_commands = _run_with(monkeypatch, code=0, stdout="7 passed\n")
    local_spark_check.main([])
    assert test_commands[0][: len(local_spark_check.ISOLATED)] == command[: len(local_spark_check.ISOLATED)]


def test_the_warm_up_retries_with_a_growing_backoff_until_it_resolves(monkeypatch: pytest.MonkeyPatch) -> None:
    commands, sleeps = _warm_with(monkeypatch, [1, None, 0])
    assert local_spark_check.main(["--warm"]) == 0
    assert len(commands) == 3
    assert sleeps == [15, 30]


def test_the_warm_up_fails_with_the_last_ivy_error_after_four_attempts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    commands, sleeps = _warm_with(monkeypatch, [1, 1, 1, 1])
    assert local_spark_check.main(["--warm"]) == 1
    assert len(commands) == 4
    assert sleeps == [15, 30, 60]
    err = capsys.readouterr().err
    assert "ivy error 4" in err
    assert "after 4 attempts" in err

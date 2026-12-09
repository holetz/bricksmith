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


def test_a_skip_or_an_empty_selection_fails_the_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    _run_with(monkeypatch, code=0, stdout="6 passed, 1 skipped in 1.0s\n")
    assert local_spark_check.main([]) == 1
    _run_with(monkeypatch, code=0, stdout="no tests ran\n")
    assert local_spark_check.main([]) == 1


def test_a_failing_run_returns_its_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    _run_with(monkeypatch, code=3, stdout="1 failed\n")
    assert local_spark_check.main(["tests/unit/x.py"]) == 3

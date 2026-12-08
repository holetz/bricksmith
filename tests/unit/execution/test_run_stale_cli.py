"""bricksmith run stale: lists the minimal rerun of a queued run whose input was rewritten, as a plan to apply."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.context import ExecutionContext
from bricksmith.errors import EXIT_OK, EXIT_USAGE, EXIT_VALIDATION
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import cli
from bricksmith.runner.fingerprint import (
    DEFAULT_DIR,
    FileFingerprintStore,
    FingerprintRecorder,
    InputFingerprint,
)
from bricksmith.runner.queue import MemoryQueueStore, freeze_plan
from tests.unit.execution.test_input_fingerprint import external_project
from tests.unit.execution.test_task_queue import tid

if TYPE_CHECKING:
    from pathlib import Path

EVENTS = "raw.src.events"
CTX = ExecutionContext(environment="test", parameters={})


class Source:
    def __init__(self, version: str) -> None:
        self.version = version

    def fingerprint(self, physical: str) -> InputFingerprint:
        return InputFingerprint(physical, self.version)


@pytest.fixture
def opened(tmp_path: Path) -> Path:
    """A project whose queue run-1 opened with the events table at version v1."""
    root = external_project(tmp_path)
    plan = build_plan(load_graph(root, context=CTX))
    recorder = FingerprintRecorder(Source("v1"), FileFingerprintStore(root / DEFAULT_DIR))
    freeze_plan(plan, MemoryQueueStore(), "run-1", fingerprints=recorder)
    return root


def current(monkeypatch: pytest.MonkeyPatch, version: str) -> None:
    monkeypatch.setattr(cli, "source_factory", lambda _args: Source(version))


def test_an_unchanged_input_lists_nothing_and_exits_zero(
    opened: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    current(monkeypatch, "v1")

    code = main(["run", "stale", "run-1", "--project", str(opened), "--json"])

    assert code == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["rewritten"] == []
    assert payload["dependents"] == []
    assert payload["plan"] is None


def test_a_rewritten_input_lists_exactly_its_dependents_and_exits_one(
    opened: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    current(monkeypatch, "v2")

    code = main(["run", "stale", "run-1", "--project", str(opened), "--json"])

    assert code == EXIT_VALIDATION
    payload = json.loads(capsys.readouterr().out)
    assert [c["physical"] for c in payload["rewritten"]] == [EVENTS]
    assert [d["task_id"] for d in payload["dependents"]] == [tid("a"), tid("b")]


def test_the_written_plan_is_accepted_by_run_apply_with_grants(
    opened: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    current(monkeypatch, "v2")
    out = opened / "rerun.json"
    main(["run", "stale", "run-1", "--project", str(opened), "--out", str(out)])
    capsys.readouterr()
    written = json.loads(out.read_text(encoding="utf-8"))

    code = main(
        [
            "run",
            "apply",
            "--project",
            str(opened),
            "--plan",
            str(out),
            "--authorize",
            f"{tid('a')}_t:write",
            "--dry-run",
            "--json",
        ]
    )

    assert [e["task_id"] for e in written["entries"] if e["action"] == "run"] == [tid("a"), tid("b")]
    assert code == EXIT_OK


def test_a_run_with_no_record_is_a_usage_error(opened: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["run", "stale", "run-9", "--project", str(opened)])

    assert code == EXIT_USAGE
    assert "no fingerprints were recorded for run run-9" in capsys.readouterr().err

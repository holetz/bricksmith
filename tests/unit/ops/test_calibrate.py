"""The calibration proposal: profile, weight and drift per task from the run log's metrics rows."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from bricksmith.cli.main import main
from bricksmith.ops.calibrate import propose
from bricksmith.ops.runlog import RunLog, RunRecord, TaskRecord

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    import pytest


def _spark(**fields: Any) -> dict[str, Any]:  # noqa: ANN401 - metric fields
    return {"available": True, "note": "", "cpu_seconds": 10.0, "shuffle_read_bytes": 0, "shuffle_write_bytes": 0,
            "memory_spill_bytes": 0, "disk_spill_bytes": 0, **fields}  # fmt: skip


def _log(history: Mapping[str, Sequence[tuple[float, dict[str, Any] | None]]]) -> RunLog:
    """Runs newest first; ``history[task]`` lists (seconds, spark row) newest first."""
    count = max(len(v) for v in history.values())
    runs = []
    for index in range(count):
        tasks = {
            task: TaskRecord(task, "succeeded", seconds=samples[index][0], spark=samples[index][1])
            for task, samples in history.items()
            if index < len(samples)
        }
        runs.append(RunRecord(f"r{index}", tasks=tasks))
    return RunLog(runs)


def test_profiles_and_weights_follow_the_median_metrics() -> None:
    log = _log({
        "tiny": [(5.0, _spark(cpu_seconds=5.0))] * 3,
        "mid": [(50.0, _spark(cpu_seconds=300.0))] * 3,
        "big": [(900.0, _spark(cpu_seconds=2000.0))] * 3,
        "spills": [(80.0, _spark(cpu_seconds=10.0, disk_spill_bytes=1))] * 3,
        "shuffles": [(80.0, _spark(cpu_seconds=10.0, shuffle_write_bytes=10**9))] * 3,
    })  # fmt: skip
    got = {p.task_id: (p.profile, p.weight) for p in propose(log).proposals}
    assert got == {
        "tiny": ("light", 1), "mid": ("standard", 2), "big": ("heavy", 4),
        "spills": ("heavy", 4), "shuffles": ("standard", 2),
    }  # fmt: skip


def test_a_task_without_measured_runs_is_insufficient_with_the_reason() -> None:
    unavailable = {"available": False, "note": "no classic SparkContext (X)"}
    log = _log({"serverless": [(3.0, unavailable)], "plain": [(2.0, None)]})
    got = {p.task_id: p for p in propose(log).proposals}
    assert got["serverless"].profile == "insufficient"
    assert got["serverless"].weight is None
    assert "no classic SparkContext" in got["serverless"].note
    assert "--spark-metrics" in got["plain"].note


def test_drift_flags_slower_and_faster_runs_and_needs_enough_runs() -> None:
    row = _spark()
    log = _log({
        "slow": [(100.0, row)] * 3 + [(10.0, row)] * 3,
        "fast": [(10.0, row)] * 3 + [(100.0, row)] * 3,
        "steady": [(10.0, row)] * 6,
        "short": [(100.0, row)] * 3,
    })  # fmt: skip
    got = {p.task_id: p for p in propose(log).proposals}
    assert [got[t].drift for t in ("slow", "fast", "steady", "short")] == ["slower", "faster", "", ""]
    assert "not enough runs" in got["short"].note


def test_declared_weights_come_from_the_plan() -> None:
    entry = SimpleNamespace(task_id="mid", ops={"weight": 3})
    log = _log({"mid": [(1.0, _spark(cpu_seconds=300.0))]})
    plan: Any = SimpleNamespace(entries=(entry,))
    assert propose(log, plan).proposals[0].declared_weight == 3


def test_ops_calibrate_prints_a_proposal_and_writes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    events = tmp_path / "events.jsonl"
    lines = []
    for day, run in ((1, "a"), (2, "b")):
        stamp = f"2026-01-0{day}T00:00:00+00:00"
        lines.append(json.dumps({"kind": "run_started", "run_id": run, "time": stamp, "plan_fingerprint": "fp"}))
        finished = {"kind": "task_finished", "run_id": run, "time": stamp, "task_id": "t", "state": "succeeded",
                    "seconds": 4.0, "fields": {"spark": _spark(cpu_seconds=5.0)}}  # fmt: skip
        lines.append(json.dumps(finished))
    events.write_text("\n".join(lines) + "\n", encoding="utf-8")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    assert main(["ops", "calibrate", "--log", str(events), "--json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["applied"] is False
    assert [(t["task_id"], t["profile"], t["runs"]) for t in payload["tasks"]] == [("t", "light", 2)]
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before
    assert main(["ops", "calibrate", "--log", str(events)]) == 0
    assert "nothing is applied" in capsys.readouterr().out

"""The startup report reproduces from the run log: medians and 90th percentiles per worker class and phase."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from bricksmith.ops.events import RUN_STARTED, WORKER_STARTED, Event
from bricksmith.runner.startup import (
    WorkerStartup,
    nearest_rank,
    parse_worker_startups,
    read_worker_startups,
    startup_report,
)

if TYPE_CHECKING:
    from pathlib import Path


def line(run_id: str, record: WorkerStartup, kind: str = WORKER_STARTED) -> str:
    return Event(kind, run_id, "fp", fields=record.to_dict()).to_json_line()


def worker(name: str, worker_class: str, *instants: float) -> WorkerStartup:
    submit, ready, installed, claim = instants
    return WorkerStartup(name, worker_class, submit, ready, installed, claim)


def log() -> list[str]:
    small = [worker(f"s{i}", "default", 0, 20 + i, 50 + i, 55 + i) for i in range(10)]
    big = [worker("b1", "big", 0, 100, 160, 170), worker("b2", "big", 0, 140, 220, 240)]
    return [line("r1", w) for w in small[:5]] + [line("r2", w) for w in small[5:] + big]


def test_the_report_gives_median_and_p90_per_class_and_phase() -> None:
    parsed = parse_worker_startups(log())
    report = startup_report(parsed.workers)
    big, default = report.classes
    assert (default.worker_class, default.workers, big.worker_class, big.workers) == ("default", 10, "big", 2)
    ready = default.phases["submit_to_ready"]
    assert (ready.samples, ready.median, ready.p90) == (10, 24.5, 28.0)
    assert default.phases["total"].median == 59.5
    assert big.phases["submit_to_ready"].median == 120.0
    assert big.phases["submit_to_ready"].p90 == 140.0
    assert big.phases["ready_to_installed"].median == 70.0


def test_the_report_is_the_same_when_rebuilt_from_a_log_store(tmp_path: Path) -> None:
    store = tmp_path / "events.jsonl"
    store.write_text("\n".join(log()) + "\n", encoding="utf-8")
    first = startup_report(read_worker_startups(store).workers)
    assert first.to_dict() == startup_report(parse_worker_startups(log()).workers).to_dict()
    assert json.loads(json.dumps(first.to_dict()))["classes"][1]["phases"]["total"]["samples"] == 10


def test_a_line_that_is_not_an_event_is_skipped_and_counted_and_other_kinds_are_ignored() -> None:
    lines = ["not json", '{"no": "kind"}', "[]", "", line("r1", WorkerStartup("w"), RUN_STARTED), *log()[:1]]
    parsed = parse_worker_startups(lines)
    assert parsed.skipped == 3
    assert [w.worker_id for w in parsed.workers] == ["s0"]


def test_a_run_id_keeps_only_that_runs_workers() -> None:
    assert len(parse_worker_startups(log(), "r1").workers) == 5
    assert len(parse_worker_startups(log(), "r2").workers) == 7
    assert parse_worker_startups(log(), "nope").workers == ()


def test_a_negative_interval_is_left_out_and_counted() -> None:
    skewed = worker("w", "default", 100, 90, 120, 130)
    report = startup_report([skewed, worker("v", "default", 0, 10, 20, 30)])
    assert report.negative == 1
    assert report.classes[0].phases["submit_to_ready"].samples == 1
    assert any("negative" in text for text in report.lines())


def test_a_missing_store_and_an_empty_report_say_so(tmp_path: Path) -> None:
    assert read_worker_startups(tmp_path / "none.jsonl").workers == ()
    assert startup_report([]).lines() == ["no worker startup recorded"]


def test_nearest_rank_is_always_an_observed_value() -> None:
    assert nearest_rank([1.0], 0.9) == 1.0
    assert nearest_rank([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0], 0.9) == 9.0
    assert nearest_rank([1.0, 2.0], 0.9) == 2.0


def test_text_lines_name_each_class_phase_and_sample_count() -> None:
    lines = startup_report(parse_worker_startups(log()).workers).lines()
    assert lines[0] == "class    big  workers 2"
    assert any("submit_to_ready" in text and "p90 140.0s" in text and "samples 2" in text for text in lines)

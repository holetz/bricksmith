"""Input fingerprints: external inputs are fingerprinted, stored and read back; a failing source never raises."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import UsageError
from bricksmith.plan import Plan
from bricksmith.plan.model import RUN, SKIP, PlanEntry, ReadBinding, Selection, Target
from bricksmith.runner.fingerprint import (
    MISSING,
    OK,
    UNREADABLE,
    FileFingerprintStore,
    FingerprintRecord,
    FingerprintRecorder,
    InputFingerprint,
    MemoryFingerprintStore,
    external_inputs,
    take_fingerprints,
)
from bricksmith.runner.queue import MemoryQueueStore, freeze_plan

if TYPE_CHECKING:
    from pathlib import Path


def entry(
    name: str, *reads: str, writes: str = "", depends: tuple[str, ...] = (), action: str = RUN, period: object = None
) -> PlanEntry:
    return PlanEntry(
        task_id=f"main.flow.{name}", action=action, reason="", selected_by="root", kind="table", path=f"{name}.py",
        cls=name.title(), depends_on=tuple(f"main.flow.{d}" for d in depends),
        reads=tuple(ReadBinding(r, "data", r) for r in reads),
        targets=(Target(writes or f"{name}_t", writes or f"{name}_t", ("overwrite",)),), period=period,  # type: ignore[arg-type]
    )  # fmt: skip


def plan_of(*entries: PlanEntry) -> Plan:
    return Plan(Selection(), "graph-1", tuple(entries))


class Source:
    def __init__(self, known: dict[str, InputFingerprint], broken: tuple[str, ...] = ()) -> None:
        self.known, self.broken, self.asked = known, broken, []

    def fingerprint(self, physical: str) -> InputFingerprint:
        self.asked.append(physical)
        if physical in self.broken:
            msg = "no connection"
            raise RuntimeError(msg)
        return self.known.get(physical, InputFingerprint(physical, state=MISSING))


PLAN = plan_of(entry("a", "raw.x", "raw.y"), entry("b", "a_t", "raw.y", depends=("a",)))


def test_external_inputs_are_the_reads_no_entry_of_the_plan_writes() -> None:
    assert external_inputs(PLAN) == ("raw.x", "raw.y")


def test_a_skipped_entry_reads_nothing_the_run_needs() -> None:
    plan = plan_of(entry("a", "raw.x"), entry("b", "raw.z", action=SKIP))

    assert external_inputs(plan) == ("raw.x",)


def test_each_external_input_is_fingerprinted_once() -> None:
    source = Source({"raw.x": InputFingerprint("raw.x", "5@t")})

    taken = take_fingerprints(PLAN, source)

    assert sorted(taken) == ["raw.x", "raw.y"]
    assert sorted(source.asked) == ["raw.x", "raw.y"]
    assert taken["raw.x"].version == "5@t"
    assert taken["raw.y"].state == MISSING


def test_a_failing_source_records_the_input_unreadable_and_raises_nothing() -> None:
    taken = take_fingerprints(PLAN, Source({}, broken=("raw.x",)))

    assert taken["raw.x"].state == UNREADABLE
    assert taken["raw.y"].state == MISSING


def test_a_record_round_trips_through_json() -> None:
    inputs = {"raw.x": InputFingerprint("raw.x", "5@t", {"2026-01-31": 10}, OK)}
    record = FingerprintRecord("run-1", "2026-12-08T00:00:00+00:00", PLAN, inputs)

    again = FingerprintRecord.from_json(record.to_json())

    assert again.inputs == inputs
    assert again.plan.fingerprint == PLAN.fingerprint
    assert again.run_id == "run-1"


def test_a_file_that_is_no_record_is_refused() -> None:
    with pytest.raises(UsageError, match="not a fingerprint record"):
        FingerprintRecord.from_json('{"version": 99}')


def test_the_file_store_keeps_one_file_per_run(tmp_path: Path) -> None:
    store = FileFingerprintStore(tmp_path / "fp")
    record = FingerprintRecord("run-1", "t", PLAN, {})

    assert store.load("run-1") is None
    store.save(record)

    assert (tmp_path / "fp" / "run-1.json").is_file()
    assert store.load("run-1") is not None


@pytest.mark.parametrize("run_id", ["../x", "a/b", "", ".."])
def test_a_run_id_that_cannot_name_a_file_is_refused(tmp_path: Path, run_id: str) -> None:
    with pytest.raises(UsageError, match="cannot name a fingerprint file"):
        FileFingerprintStore(tmp_path).load(run_id)


def test_the_recorder_takes_and_saves_the_record() -> None:
    store = MemoryFingerprintStore()
    source = Source({"raw.x": InputFingerprint("raw.x", "5@t")})

    record = FingerprintRecorder(source, store).record(PLAN, "run-1", now=0.0)

    assert store.load("run-1") == record
    assert record.taken == "1970-01-01T00:00:00+00:00"


# --- taken when a queue opens ----------------------------------------------------------------------------------------


def test_a_new_queue_records_the_fingerprints_and_a_restart_keeps_them() -> None:
    store, queue = MemoryFingerprintStore(), MemoryQueueStore()
    first = FingerprintRecorder(Source({"raw.x": InputFingerprint("raw.x", "5@t")}), store)
    freeze_plan(PLAN, queue, "run-1", now=0.0, fingerprints=first)
    again = FingerprintRecorder(Source({"raw.x": InputFingerprint("raw.x", "9@t")}), store)

    freeze_plan(PLAN, queue, "run-1", now=50.0, fingerprints=again)

    record = store.load("run-1")
    assert record is not None
    assert record.inputs["raw.x"].version == "5@t"
    assert record.taken == "1970-01-01T00:00:00+00:00"


def test_a_queue_opened_without_a_recorder_records_nothing() -> None:
    store = MemoryFingerprintStore()

    freeze_plan(PLAN, MemoryQueueStore(), "run-1")

    assert store.load("run-1") is None


def test_a_failing_source_does_not_keep_the_queue_from_opening() -> None:
    store = MemoryFingerprintStore()

    rows = freeze_plan(
        PLAN, MemoryQueueStore(), "run-1", fingerprints=FingerprintRecorder(Source({}, ("raw.x",)), store)
    )

    assert len(rows) == len(PLAN.entries)
    record = store.load("run-1")
    assert record is not None
    assert record.inputs["raw.x"].state == UNREADABLE

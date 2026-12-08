"""Input fingerprints: external inputs are fingerprinted, stored and read back; a failing source never raises."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import PlanError, UsageError
from bricksmith.graph import load_graph
from bricksmith.params import Period
from bricksmith.plan import Plan, build_plan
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
    compare,
    dependents,
    external_inputs,
    stale_plan,
    take_fingerprints,
)
from bricksmith.runner.queue import MemoryQueueStore, freeze_plan
from tests.unit.execution.test_task_queue import task_file, tid, write_project

if TYPE_CHECKING:
    from pathlib import Path


CTX = ExecutionContext(environment="test", parameters={})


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


# --- the minimal rerun ---------------------------------------------------------------------------------------------


def month(end: str, start: str) -> Period:
    return Period("month_end", date.fromisoformat(start), date.fromisoformat(end))


def known(**versions: str) -> dict[str, InputFingerprint]:
    return {name.replace("_", "."): InputFingerprint(name.replace("_", "."), v) for name, v in versions.items()}


RECORD = FingerprintRecord("run-1", "t", PLAN, known(raw_x="5@t", raw_y="2@t"))


def test_an_unchanged_input_lists_nothing() -> None:
    assert compare(RECORD, known(raw_x="5@t", raw_y="2@t")) == ()


def test_a_rewritten_input_lists_exactly_its_dependents() -> None:
    changed = compare(RECORD, known(raw_x="6@t2", raw_y="2@t"))

    assert [c.physical for c in changed] == ["raw.x"]
    assert [d.task_id for d in dependents(PLAN, changed)] == ["main.flow.a", "main.flow.b"]
    reasons = {d.task_id: d.because for d in dependents(PLAN, changed)}
    assert reasons["main.flow.a"] == "reads raw.x, rewritten since the run opened"
    assert reasons["main.flow.b"] == "follows main.flow.a"


def test_a_reader_of_a_rewritten_input_does_not_drag_in_a_task_that_only_reads_other_inputs() -> None:
    plan = plan_of(entry("a", "raw.x"), entry("c", "raw.y"), entry("b", "a_t", depends=("a",)))
    record = FingerprintRecord("run-1", "t", plan, known(raw_x="5@t", raw_y="2@t"))

    changed = compare(record, known(raw_x="6@t2", raw_y="2@t"))

    assert [d.task_id for d in dependents(plan, changed)] == ["main.flow.a", "main.flow.b"]


def test_an_unreadable_side_counts_as_rewritten() -> None:
    now = {"raw.x": InputFingerprint("raw.x", state=UNREADABLE), "raw.y": InputFingerprint("raw.y", "2@t")}

    assert [c.physical for c in compare(RECORD, now)] == ["raw.x"]
    assert "unreadable" in compare(RECORD, now)[0].reason


def test_a_table_that_appeared_or_vanished_is_rewritten() -> None:
    now = {"raw.x": InputFingerprint("raw.x", state=MISSING), "raw.y": InputFingerprint("raw.y", "2@t")}

    assert compare(RECORD, now)[0].reason == "was ok, is missing"


def test_a_missing_input_that_stays_missing_lists_nothing() -> None:
    gone = {"raw.x": InputFingerprint("raw.x", state=MISSING)}
    record = FingerprintRecord("run-1", "t", PLAN, gone)

    assert compare(record, gone) == ()


def test_partition_counts_decide_when_there_is_no_version() -> None:
    before = {"raw.x": InputFingerprint("raw.x", partitions={"2026-01-31": 3, "2026-02-28": 4})}
    record = FingerprintRecord("run-1", "t", PLAN, before)
    now = {"raw.x": InputFingerprint("raw.x", partitions={"2026-01-31": 3, "2026-02-28": 5})}

    assert compare(record, now)[0].changed == ("2026-02-28",)
    assert compare(record, before) == ()


def _three_months() -> Plan:
    return plan_of(
        entry("jan", "raw.x", period=month("2026-01-31", "2026-01-01")),
        entry("feb", "raw.x", period=month("2026-02-28", "2026-02-01")),
        entry("mar", "raw.x", period=month("2026-03-31", "2026-03-01")),
    )


def test_an_unversioned_partition_rewrite_lists_only_the_periods_it_touches() -> None:
    plan = _three_months()
    before = {"raw.x": InputFingerprint("raw.x", partitions={"2026-01-15": 3, "2026-02-10": 4, "2026-03-02": 1})}
    after = {"raw.x": InputFingerprint("raw.x", partitions={"2026-01-15": 3, "2026-02-10": 9, "2026-03-02": 1})}
    record = FingerprintRecord("run-1", "t", plan, before)

    listed = dependents(plan, compare(record, after))

    assert [(d.task_id, d.period) for d in listed] == [("main.flow.feb", "2026-02-28")]


def test_a_versioned_rewrite_lists_every_reader_even_when_counts_place_it_in_one_partition() -> None:
    # A new version can replace a partition in place and keep its row count: counts cannot rule a period out.
    plan = _three_months()
    before = {"raw.x": InputFingerprint("raw.x", "5@t", {"2026-01-15": 10, "2026-02-10": 20, "2026-03-02": 1})}
    after = {"raw.x": InputFingerprint("raw.x", "6@t", {"2026-01-15": 11, "2026-02-10": 20, "2026-03-02": 1})}
    record = FingerprintRecord("run-1", "t", plan, before)

    listed = dependents(plan, compare(record, after))

    assert [d.period for d in listed] == ["2026-01-31", "2026-02-28", "2026-03-31"]


def test_a_rewrite_that_cannot_be_placed_in_a_period_lists_every_period() -> None:
    plan = plan_of(
        entry("jan", "raw.x", period=month("2026-01-31", "2026-01-01")),
        entry("feb", "raw.x", period=month("2026-02-28", "2026-02-01")),
    )
    record = FingerprintRecord("run-1", "t", plan, known(raw_x="5@t"))

    listed = dependents(plan, compare(record, known(raw_x="6@t")))

    assert [d.period for d in listed] == ["2026-01-31", "2026-02-28"]


def test_a_segmented_entry_carries_its_segments_into_the_listing() -> None:
    segmented = replace(entry("a", "raw.x"), segments=(("region", ("south",)),))
    plan = plan_of(segmented)
    record = FingerprintRecord("run-1", "t", plan, known(raw_x="5@t"))

    listed = dependents(plan, compare(record, known(raw_x="6@t")))

    assert listed[0].segments == (("region", ("south",)),)


def external_project(root: Path) -> Path:
    """a reads an external table, b follows a, c is unrelated."""
    reader = task_file("a").replace("outputs = 'a_t'", "outputs = 'a_t'\n    external = 'raw.src.events'")
    reader = reader.replace(
        "    def run(self, ctx):\n", "    def run(self, ctx):\n        ctx.read_external('raw.src.events')\n"
    )
    return write_project(root, {"a": reader, "b": task_file("b", "a"), "c": task_file("c")})


def test_the_rerun_plan_holds_only_the_dependents_and_carries_no_grants(tmp_path: Path) -> None:
    graph = load_graph(external_project(tmp_path), context=CTX)
    plan = build_plan(graph)
    record = FingerprintRecord("run-1", "t", plan, {"raw.src.events": InputFingerprint("raw.src.events", "5@t")})
    now = {"raw.src.events": InputFingerprint("raw.src.events", "6@t")}

    listed = dependents(plan, compare(record, now))
    rerun = stale_plan(plan, [d.task_id for d in listed], graph)

    assert [d.task_id for d in listed] == [tid("a"), tid("b")]
    assert [e.task_id for e in rerun.to_run] == [tid("a"), tid("b")]
    assert tid("c") not in [e.task_id for e in rerun.entries]
    assert rerun.grants == ()
    assert not rerun.errors


def test_nothing_to_redo_is_refused(tmp_path: Path) -> None:
    graph = load_graph(external_project(tmp_path), context=CTX)

    with pytest.raises(PlanError, match="nothing to plan"):
        stale_plan(build_plan(graph), [], graph)


def test_a_staged_run_is_not_replanned(tmp_path: Path) -> None:
    graph = load_graph(external_project(tmp_path), context=CTX)
    staged = replace(build_plan(graph), selection=Selection(staging=(("mode", "schema"),)))

    with pytest.raises(PlanError, match="staged run"):
        stale_plan(staged, [tid("a")], graph)

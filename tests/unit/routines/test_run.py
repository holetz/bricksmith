"""run_routine: one ledger line per run, exceptions recorded as unknown, alerts by severity, status and overdue."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from bricksmith.ops.notify import AlertNotifier
from bricksmith.routines.config import RoutineSpec
from bricksmith.routines.ledger import JsonlLedgerStore
from bricksmith.routines.model import RoutineContext, RoutineFinding, RoutineResult
from bricksmith.routines.run import RoutineStatus, due_grace, routine_status, run_routine

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
SPEC = RoutineSpec("doctor", timedelta(days=7), "7d", "warning")


class Capture:
    name = "capture"

    def __init__(self) -> None:
        self.payloads: list[Mapping[str, Any]] = []

    def deliver(self, payload: Mapping[str, Any]) -> None:
        self.payloads.append(payload)


def context(tmp_path: Path, when: datetime = NOW) -> RoutineContext:
    return RoutineContext(tmp_path, clock=lambda: when)


def result(state: str, *findings: RoutineFinding) -> RoutineResult:
    return RoutineResult(state, findings, (), "summary")


def test_a_run_appends_exactly_one_line_with_start_end_state_codes_and_version(tmp_path: Path) -> None:
    store = JsonlLedgerStore.for_project(tmp_path)
    finding = RoutineFinding("B2", "warning", "x", "d")
    outcome = run_routine(
        SPEC, context(tmp_path), store, routine=lambda _c: result("attention", finding), version="9.9"
    )
    assert outcome.exit_ok
    entry = store.last("doctor")
    assert entry is not None
    assert entry == outcome.entry
    assert (entry.started, entry.finished, entry.state, entry.codes, entry.version) == (
        "2026-03-10T12:00:00+00:00", "2026-03-10T12:00:00+00:00", "attention", ("B2",), "9.9",
    )  # fmt: skip
    run_routine(SPEC, context(tmp_path), store, routine=lambda _c: result("ok"))
    assert len(store.entries("doctor")) == 2


def test_a_raising_routine_is_recorded_as_unknown_with_the_error_class(tmp_path: Path) -> None:
    store = JsonlLedgerStore.for_project(tmp_path)

    def boom(_context: RoutineContext) -> RoutineResult:
        msg = "broke"
        raise KeyError(msg)

    outcome = run_routine(SPEC, context(tmp_path), store, routine=boom)
    assert outcome.result.state == "unknown"
    assert not outcome.exit_ok
    assert outcome.entry.error == "KeyError"
    assert outcome.entry.codes == ("RT001",)


def test_a_wrong_return_type_is_unknown(tmp_path: Path) -> None:
    outcome = run_routine(
        SPEC,
        context(tmp_path),
        JsonlLedgerStore.for_project(tmp_path),
        routine=lambda _c: "ok",  # type: ignore[arg-type,return-value]
    )
    assert outcome.entry.state == "unknown"
    assert outcome.entry.error == "TypeError"


def test_alerts_go_out_for_findings_at_or_above_the_routine_severity(tmp_path: Path) -> None:
    adapter = Capture()
    notifier = AlertNotifier([adapter])
    findings = (RoutineFinding("I1", "info", "a", "low"), RoutineFinding("W1", "warning", "b", "mid"))
    outcome = run_routine(
        SPEC, context(tmp_path), JsonlLedgerStore.for_project(tmp_path), notifier=notifier,
        routine=lambda _c: result("failed", *findings),
    )  # fmt: skip
    assert [p["error_class"] for p in adapter.payloads] == ["W1"]
    assert len(outcome.deliveries) == 1
    assert not outcome.exit_ok


def test_no_notifier_sends_nothing_and_an_ok_run_sends_nothing(tmp_path: Path) -> None:
    adapter = Capture()
    run_routine(SPEC, context(tmp_path), JsonlLedgerStore.for_project(tmp_path), routine=lambda _c: result("ok"))
    run_routine(
        SPEC, context(tmp_path), JsonlLedgerStore.for_project(tmp_path), notifier=AlertNotifier([adapter]),
        routine=lambda _c: result("ok"),
    )  # fmt: skip
    assert adapter.payloads == []


def test_status_is_overdue_when_never_run_or_last_success_is_old(tmp_path: Path) -> None:
    store = JsonlLedgerStore.for_project(tmp_path)
    never = routine_status(SPEC, store, NOW)
    assert (never.overdue, never.last_state, never.last_success) == (True, "never", "")
    run_routine(SPEC, context(tmp_path, NOW - timedelta(days=10)), store, routine=lambda _c: result("ok"))
    assert routine_status(SPEC, store, NOW).overdue
    run_routine(SPEC, context(tmp_path, NOW - timedelta(days=2)), store, routine=lambda _c: result("attention"))
    fresh = routine_status(SPEC, store, NOW)
    assert not fresh.overdue
    assert RoutineStatus.from_dict(fresh.to_dict()) == fresh


def test_a_failed_run_does_not_reset_the_success_clock(tmp_path: Path) -> None:
    store = JsonlLedgerStore.for_project(tmp_path)
    run_routine(SPEC, context(tmp_path, NOW - timedelta(days=10)), store, routine=lambda _c: result("ok"))
    run_routine(SPEC, context(tmp_path, NOW - timedelta(days=1)), store, routine=lambda _c: result("failed"))
    status = routine_status(SPEC, store, NOW)
    assert status.overdue
    assert status.last_state == "failed"


def test_a_daily_routine_is_due_when_the_scheduler_fires_seconds_early(tmp_path: Path) -> None:
    store = JsonlLedgerStore.for_project(tmp_path)
    daily = RoutineSpec("finops", timedelta(days=1), "1d", "warning")
    ticks = iter([NOW, NOW + timedelta(seconds=40)])
    ctx = RoutineContext(tmp_path, clock=lambda: next(ticks))
    run_routine(daily, ctx, store, routine=lambda _c: result("ok"))
    status = routine_status(daily, store, NOW + timedelta(days=1) - timedelta(seconds=30))
    assert status.overdue
    assert not routine_status(daily, store, NOW + timedelta(hours=17)).overdue


def test_a_routine_that_cannot_load_leaves_an_unknown_ledger_line(tmp_path: Path) -> None:
    store = JsonlLedgerStore.for_project(tmp_path)
    spec = RoutineSpec("ghost", timedelta(days=1), "1d", "warning", use="no_such_module_552:nothing")
    outcome = run_routine(spec, context(tmp_path), store)
    assert outcome.entry.state == "unknown"
    assert outcome.entry.error
    assert store.last("ghost") == outcome.entry


def test_a_daily_routine_runs_when_the_scheduler_starts_later_than_the_day_before(tmp_path: Path) -> None:
    store = JsonlLedgerStore.for_project(tmp_path)
    daily = RoutineSpec("finops", timedelta(days=1), "1d", "warning")
    started = NOW.replace(hour=6, minute=47)
    ticks = iter([started, started + timedelta(seconds=40)])
    run_routine(daily, RoutineContext(tmp_path, clock=lambda: next(ticks)), store, routine=lambda _c: result("ok"))
    next_tick = started + timedelta(days=1) - timedelta(minutes=27)
    assert routine_status(daily, store, next_tick).overdue


def test_the_due_grace_is_a_quarter_of_every_between_five_minutes_and_six_hours() -> None:
    assert due_grace(timedelta(minutes=5)) == timedelta(minutes=5)
    assert due_grace(timedelta(hours=1)) == timedelta(minutes=15)
    assert due_grace(timedelta(days=1)) == timedelta(hours=6)
    assert due_grace(timedelta(days=30)) == timedelta(hours=6)

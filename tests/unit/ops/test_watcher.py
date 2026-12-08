"""The readiness watcher: one record and one notice per transition, and no run started unless configured."""
# ruff: noqa: ARG002 - tiny fakes

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.ops import (
    AlertNotifier,
    InputSpec,
    MemoryStateStore,
    TableStats,
    WatcherConfig,
    WatchError,
    WatchScope,
    watch_once,
)
from bricksmith.ops.errors import OpsConfigError
from bricksmith.ops.watcher import READY, UNAVAILABLE, WAITING, load_watcher_config

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

NOW = datetime(2026, 11, 30, 12, tzinfo=UTC).timestamp()
SCOPE = WatchScope("2026-11")
INPUTS = [InputSpec("main.src.orders_{period}", min_rows=10), InputSpec("main.src.rates", min_rows=1)]


class FakeInspector:
    def __init__(self, rows: Mapping[str, int | None]) -> None:
        self.rows = dict(rows)
        self.calls: list[str] = []

    def inspect(self, name: str, *, null_columns: Sequence[str] = ()) -> TableStats:
        self.calls.append(name)
        if name not in self.rows:
            return TableStats(name, exists=False)
        return TableStats(name, row_count=self.rows[name])


class Adapter:
    name = "recording"

    def __init__(self) -> None:
        self.payloads: list[Mapping[str, Any]] = []

    def deliver(self, payload: Mapping[str, Any]) -> None:
        self.payloads.append(payload)


class Starter:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[tuple[str, WatchScope]] = []
        self.fail = fail

    def start(self, command: str, scope: WatchScope) -> None:
        self.calls.append((command, scope))
        if self.fail:
            msg = "boom"
            raise RuntimeError(msg)


def notifier() -> tuple[AlertNotifier, Adapter]:
    adapter = Adapter()
    return AlertNotifier([adapter], dedup_window_seconds=0), adapter


READY_ROWS = {"main.src.orders_2026-11": 50, "main.src.rates": 3}


def test_two_evaluations_with_the_same_state_emit_one_notice() -> None:
    store, (notify, adapter) = MemoryStateStore(), notifier()
    inspector = FakeInspector(READY_ROWS)

    first = watch_once(SCOPE, INPUTS, inspector, store, notifier=notify, now=NOW)
    second = watch_once(SCOPE, INPUTS, inspector, store, notifier=notify, now=NOW + 60)

    assert first.state == READY
    assert first.transition is not None
    assert second.transition is None
    assert len(adapter.payloads) == 1
    assert len(store.history("2026-11")) == 1


def test_notify_mode_never_starts_a_run() -> None:
    starter = Starter()
    result = watch_once(
        SCOPE, INPUTS, FakeInspector(READY_ROWS), MemoryStateStore(), starter=starter, now=NOW,
    )  # fmt: skip

    assert result.state == READY
    assert not result.started
    assert starter.calls == []
    assert result.command == "bricksmith run apply --period 2026-11"
    assert "to open the run: bricksmith run apply --period 2026-11" in result.lines()[1]


def test_start_mode_starts_once_on_the_transition_to_ready() -> None:
    starter, store = Starter(), MemoryStateStore()
    config = WatcherConfig(mode="start", command="open-run {period}")
    inspector = FakeInspector(READY_ROWS)

    first = watch_once(SCOPE, INPUTS, inspector, store, config=config, starter=starter, now=NOW)
    second = watch_once(SCOPE, INPUTS, inspector, store, config=config, starter=starter, now=NOW + 60)

    assert first.started
    assert not second.started
    assert [c for c, _ in starter.calls] == ["open-run 2026-11"]


def test_start_mode_without_a_starter_is_refused() -> None:
    with pytest.raises(WatchError, match="needs a starter"):
        watch_once(SCOPE, INPUTS, FakeInspector({}), MemoryStateStore(), config=WatcherConfig(mode="start"))


def test_a_failed_start_is_reported_and_not_retried() -> None:
    starter, store = Starter(fail=True), MemoryStateStore()
    config = WatcherConfig(mode="start")
    inspector = FakeInspector(READY_ROWS)

    first = watch_once(SCOPE, INPUTS, inspector, store, config=config, starter=starter, now=NOW)
    watch_once(SCOPE, INPUTS, inspector, store, config=config, starter=starter, now=NOW + 60)

    assert not first.started
    assert first.start_error == "RuntimeError: boom"
    assert len(starter.calls) == 1


def test_each_transition_is_recorded_with_time_and_evidence() -> None:
    store, (notify, adapter) = MemoryStateStore(), notifier()
    inspector = FakeInspector({"main.src.rates": 3})

    watch_once(SCOPE, INPUTS, inspector, store, notifier=notify, now=NOW)
    inspector.rows["main.src.orders_2026-11"] = 50
    watch_once(SCOPE, INPUTS, inspector, store, notifier=notify, now=NOW + 100)
    inspector.rows["main.src.rates"] = 0
    watch_once(SCOPE, INPUTS, inspector, store, notifier=notify, now=NOW + 200)

    rows = store.history("2026-11")
    assert [(t.previous, t.state, t.at) for t in rows] == [
        ("", WAITING, NOW), (WAITING, READY, NOW + 100), (READY, WAITING, NOW + 200),
    ]  # fmt: skip
    assert "main.src.orders_2026-11" in rows[0].evidence
    assert "table does not exist" in rows[0].evidence
    # the first waiting observation is recorded but not announced; ready and the regression are
    assert [p["details"]["state"] for p in adapter.payloads] == [READY, WAITING]
    assert [p["severity"] for p in adapter.payloads] == ["info", "warning"]


def test_unreadable_metadata_is_unavailable_not_ready() -> None:
    class Broken:
        def inspect(self, name: str, *, null_columns: Sequence[str] = ()) -> TableStats:
            raise OSError(name)

    result = watch_once(SCOPE, INPUTS, Broken(), MemoryStateStore(), now=NOW)  # type: ignore[arg-type]

    assert result.state == UNAVAILABLE


def test_slices_are_separate_scopes_with_their_own_inputs() -> None:
    inputs = [InputSpec("main.src.{slice}_orders", min_rows=1, slice="north"), InputSpec("main.src.rates", min_rows=1)]
    inspector = FakeInspector({"main.src.north_orders": 5, "main.src.rates": 1})
    store = MemoryStateStore()

    north = watch_once(WatchScope("2026-11", "north"), inputs, inspector, store, now=NOW)
    south = watch_once(WatchScope("2026-11", "south"), inputs, inspector, store, now=NOW + 1)

    assert north.state == READY
    assert south.state == READY
    assert inspector.calls == ["main.src.north_orders", "main.src.rates", "main.src.rates"]
    assert "--slice north" in north.command
    assert [t.slice for t in store.history("2026-11")] == ["north", "south"]


def test_a_scope_with_no_input_is_refused() -> None:
    with pytest.raises(WatchError, match="no input is declared"):
        watch_once(SCOPE, [], FakeInspector({}), MemoryStateStore())


def test_the_watcher_config_defaults_to_notify(tmp_path: Path) -> None:
    assert load_watcher_config(tmp_path) == WatcherConfig()
    (tmp_path / "bricksmith.toml").write_text('[ops.watcher]\nmode = "start"\ncommand = "go {period}"\n')

    assert load_watcher_config(tmp_path) == WatcherConfig("start", "go {period}")


@pytest.mark.parametrize("body", ['mode = "auto"', "speed = 1", 'command = " "'])
def test_the_watcher_config_refuses_what_it_does_not_know(tmp_path: Path, body: str) -> None:
    (tmp_path / "bricksmith.toml").write_text(f"[ops.watcher]\n{body}\n")

    with pytest.raises(OpsConfigError):
        load_watcher_config(tmp_path)


def test_the_watcher_table_coexists_with_the_other_ops_tables(tmp_path: Path) -> None:
    from bricksmith.ops import load_ops_config  # noqa: PLC0415

    (tmp_path / "bricksmith.toml").write_text(
        '[ops.watcher]\nmode = "notify"\n\n[[ops.inputs]]\ntable = "main.src.orders_{period}"\nslice = "north"\n'
    )

    assert load_watcher_config(tmp_path).mode == "notify"
    assert load_ops_config(tmp_path).inputs[0].slice == "north"


@pytest.mark.parametrize(
    ("template", "scope", "expected"),
    [
        ("run {period}", WatchScope("2026-11"), "run 2026-11"),
        ("run {period} {slice}", WatchScope("2026-11", "north"), "run 2026-11 north"),
        ("run {period}", WatchScope("2026-11", "north"), "run 2026-11 --slice north"),
    ],
)
def test_the_command_fills_the_scope(template: str, scope: WatchScope, expected: str) -> None:
    assert WatcherConfig(command=template).command_for(scope) == expected

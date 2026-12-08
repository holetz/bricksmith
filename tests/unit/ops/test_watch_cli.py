"""bricksmith ops watch: one record and one notice per transition, exit 0 whatever the state, no start by default."""
# ruff: noqa: ARG002 - tiny fakes

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION
from bricksmith.ops import AlertNotifier, MemoryStateStore, TableStats, WatchScope
from bricksmith.ops import watch_cli as module

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

ARGS = ["--table", "main.ops.readiness_state", "--period", "2026-11"]


class Inspector:
    def __init__(self) -> None:
        self.rows = 0

    def inspect(self, name: str, *, null_columns: Sequence[str] = ()) -> TableStats:
        return TableStats(name, row_count=self.rows)


class Adapter:
    name = "recording"

    def __init__(self) -> None:
        self.payloads: list[Mapping[str, Any]] = []

    def deliver(self, payload: Mapping[str, Any]) -> None:
        self.payloads.append(payload)


class Starter:
    def __init__(self, *, fail: bool = False) -> None:
        self.commands: list[str] = []
        self.fail = fail

    def start(self, command: str, scope: WatchScope) -> None:
        self.commands.append(command)
        if self.fail:
            msg = "no"
            raise RuntimeError(msg)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    (tmp_path / "bricksmith.toml").write_text('[[ops.inputs]]\ntable = "main.src.orders"\nmin_rows = 10\n')
    found = {"store": MemoryStateStore(), "inspector": Inspector(), "adapter": Adapter(), "starter": Starter()}
    notifier = AlertNotifier([found["adapter"]], dedup_window_seconds=0)
    monkeypatch.setattr(module, "store_factory", lambda _: found["store"])
    monkeypatch.setattr(module, "inspector_factory", lambda _: found["inspector"])
    monkeypatch.setattr(module, "notifier_factory", lambda _: notifier)
    monkeypatch.setattr(module, "starter_factory", lambda _: found["starter"])
    found["project"] = str(tmp_path)
    return found


def watch(world: dict[str, Any], *extra: str) -> int:
    return main(["ops", "watch", *ARGS, "--project", world["project"], *extra])


def test_not_ready_exits_zero_and_records_the_first_observation(
    world: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert watch(world, "--json") == EXIT_OK

    payload = json.loads(capsys.readouterr().out)
    assert payload["results"][0]["state"] == "waiting"
    assert len(world["store"].history("2026-11")) == 1
    assert world["adapter"].payloads == []


def test_a_transition_to_ready_notifies_once_and_prints_the_command(
    world: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    watch(world)
    world["inspector"].rows = 50
    capsys.readouterr()

    watch(world)
    first = capsys.readouterr().out
    watch(world)
    second = capsys.readouterr().out

    assert "to open the run: bricksmith run apply --period 2026-11" in first
    assert "unchanged" in second
    assert len(world["adapter"].payloads) == 1
    assert world["starter"].commands == []


def test_start_mode_comes_only_from_the_project_file(world: dict[str, Any], tmp_path: Path) -> None:
    world["inspector"].rows = 50
    (tmp_path / "bricksmith.toml").write_text(
        '[ops.watcher]\nmode = "start"\ncommand = "open {period}"\n\n[[ops.inputs]]\ntable = "main.src.orders"\n'
    )

    assert watch(world) == EXIT_OK
    assert watch(world) == EXIT_OK

    assert world["starter"].commands == ["open 2026-11"]


def test_a_failed_start_exits_4(world: dict[str, Any], tmp_path: Path) -> None:
    world["starter"] = Starter(fail=True)
    world["inspector"].rows = 50
    (tmp_path / "bricksmith.toml").write_text(
        '[ops.watcher]\nmode = "start"\n\n[[ops.inputs]]\ntable = "main.src.orders"\n'
    )

    assert watch(world) == EXIT_VALIDATION


def test_each_slice_is_its_own_scope_and_history_lists_the_transitions(
    world: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert watch(world, "--slice", "north", "--slice", "south") == EXIT_OK
    capsys.readouterr()

    assert main(["ops", "watch-history", *ARGS, "--slice", "south", "--json"]) == EXIT_OK

    payload = json.loads(capsys.readouterr().out)
    assert [(t["slice"], t["state"]) for t in payload["transitions"]] == [("south", "waiting")]


@pytest.mark.usefixtures("world")
def test_history_of_a_period_never_watched_says_so(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ops", "watch-history", *ARGS]) == EXIT_OK
    assert "no transitions recorded" in capsys.readouterr().out

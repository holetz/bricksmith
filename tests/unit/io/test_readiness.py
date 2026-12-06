"""The readiness wait retries a starting service until it answers, a deadline passes or the service exits."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from helpers import wait_until_ready

if TYPE_CHECKING:
    from collections.abc import Callable


class StartingUpError(Exception):
    """Stands in for a driver's operational error while the server starts."""


class Clock:
    """A fake monotonic clock that only moves when the wait sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def failing(times: int, error: Exception) -> tuple[list[int], Callable[[], None]]:
    calls: list[int] = []

    def probe() -> None:
        calls.append(1)
        if len(calls) <= times:
            raise error

    return calls, probe


def test_returns_once_the_probe_answers() -> None:
    clock = Clock()
    calls, probe = failing(2, StartingUpError("the database system is starting up"))
    wait_until_ready(probe, timeout=10, retry=(StartingUpError,), clock=clock, sleep=clock.sleep)
    assert len(calls) == 3
    assert clock.sleeps == [0.5, 0.5]


def test_deadline_raises_the_elapsed_time_chained_from_the_last_error() -> None:
    clock = Clock()
    last = StartingUpError("the database system is starting up")
    calls, probe = failing(1000, last)
    with pytest.raises(TimeoutError, match=r"within 3 s") as caught:
        wait_until_ready(probe, timeout=3, interval=1, retry=(StartingUpError,), clock=clock, sleep=clock.sleep)
    assert caught.value.__cause__ is last
    assert len(calls) == 4


def test_an_exited_service_stops_the_wait_at_once() -> None:
    clock = Clock()
    calls, probe = failing(1000, StartingUpError("connection refused"))
    with pytest.raises(RuntimeError, match="exited"):
        wait_until_ready(
            probe,
            timeout=60, retry=(StartingUpError,), alive=lambda: False, clock=clock, sleep=clock.sleep,
        )  # fmt: skip
    assert len(calls) == 1
    assert clock.sleeps == []


def test_an_error_outside_the_retried_set_propagates_on_the_first_call() -> None:
    clock = Clock()
    calls, probe = failing(1000, ValueError("bad password"))
    with pytest.raises(ValueError, match="bad password"):
        wait_until_ready(probe, timeout=60, retry=(StartingUpError,), clock=clock, sleep=clock.sleep)
    assert len(calls) == 1

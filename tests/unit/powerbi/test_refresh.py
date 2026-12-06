"""The wait-for-refresh helper over a fake provider, an injected clock and sleep."""

from __future__ import annotations

import logging

import pytest

from bricksmith.portal.bi.semantic import AlreadyRunning, Refresh
from bricksmith.powerbi.refresh import RefreshFailed, RefreshTimeout, wait_for_refresh


class FakeProvider:
    """History answers come from a script: the first read is the baseline, the rest follow the trigger."""

    def __init__(self, reads: list[Refresh | None], *, busy: bool = False) -> None:
        self.reads = reads
        self.busy = busy
        self.triggered = 0

    def history(self, model: str, top: int = 10) -> list[Refresh]:
        assert (model, top) == ("m1", 1)
        item = self.reads.pop(0) if len(self.reads) > 1 else self.reads[0]
        return [item] if item else []

    def trigger(self, model: str) -> None:
        self.triggered += 1
        if self.busy:
            raise AlreadyRunning(model)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


OLD = Refresh("completed", "t0", "t0e")


def test_a_triggered_refresh_is_polled_until_it_completes() -> None:
    provider = FakeProvider([OLD, OLD, Refresh("running", "t1"), Refresh("completed", "t1", "t1e")])
    clock = Clock()
    result = wait_for_refresh(provider, "m1", poll_seconds=10, sleep=clock.sleep, clock=clock)
    assert provider.triggered == 1
    assert result.refresh == Refresh("completed", "t1", "t1e")
    assert not result.already_running
    assert clock.sleeps == [10, 10]
    assert result.waited_seconds == 20
    assert result.payload()["refresh"]["status"] == "completed"


def test_the_previous_completed_refresh_is_never_taken_for_the_new_one() -> None:
    provider = FakeProvider([OLD, OLD, OLD, Refresh("completed", "t1", "t1e")])
    clock = Clock()
    result = wait_for_refresh(provider, "m1", poll_seconds=1, sleep=clock.sleep, clock=clock)
    assert result.refresh.started == "t1"
    assert len(clock.sleeps) == 2


def test_a_model_with_no_history_waits_for_the_first_refresh() -> None:
    provider = FakeProvider([None, None, Refresh("completed", "t1", "t1e")])
    clock = Clock()
    assert wait_for_refresh(provider, "m1", sleep=clock.sleep, clock=clock).refresh.started == "t1"


def test_409_is_a_warning_and_the_running_refresh_is_followed(caplog: pytest.LogCaptureFixture) -> None:
    running = Refresh("running", "t5")
    provider = FakeProvider([running, running, Refresh("completed", "t5", "t5e")], busy=True)
    clock = Clock()
    with caplog.at_level(logging.WARNING, logger="bricksmith.powerbi.refresh"):
        result = wait_for_refresh(provider, "m1", sleep=clock.sleep, clock=clock)
    assert result.already_running
    assert result.refresh.started == "t5"
    assert "already running" in caplog.text


@pytest.mark.parametrize("status", ["failed", "cancelled", "disabled"])
def test_a_failed_refresh_raises(status: str) -> None:
    provider = FakeProvider([OLD, Refresh("running", "t1"), Refresh(status, "t1", "t1e", error='{"code":"x"}')])
    clock = Clock()
    with pytest.raises(RefreshFailed, match=f"ended {status}") as caught:
        wait_for_refresh(provider, "m1", sleep=clock.sleep, clock=clock)
    assert '{"code":"x"}' in str(caught.value)


def test_a_refresh_still_running_at_the_timeout_raises() -> None:
    provider = FakeProvider([OLD, Refresh("running", "t1")])
    clock = Clock()
    with pytest.raises(RefreshTimeout, match="within 60s \\(last state running\\)"):
        wait_for_refresh(provider, "m1", poll_seconds=15, timeout_seconds=60, sleep=clock.sleep, clock=clock)
    assert clock.sleeps == [15, 15, 15, 15]


def test_a_refresh_that_never_appears_times_out_saying_so() -> None:
    provider = FakeProvider([OLD])
    clock = Clock()
    with pytest.raises(RefreshTimeout, match="not visible yet"):
        wait_for_refresh(provider, "m1", poll_seconds=30, timeout_seconds=30, sleep=clock.sleep, clock=clock)

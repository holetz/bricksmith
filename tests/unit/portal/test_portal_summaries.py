"""The panels' summaries: computed concurrently, bounded by one deadline, cached per identity, refreshed while stale."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from bricksmith.portal.panel import Panel, PortalContext, Summary
from bricksmith.portal.registry import Registry
from bricksmith.portal.summaries import PENDING_TEXT, Summaries

if TYPE_CHECKING:
    from collections.abc import Callable, Collection
    from concurrent.futures import Future

#: Long enough that a test only reaches it on a defect; every wait below is released by an event, never slept out.
HANG = 10.0


def settle(pending: int) -> Callable[[Collection[Future[Summary]], float], None]:
    """Return a waiter that ignores the deadline and returns once only ``pending`` futures (the gated ones) are open."""

    def wait_for(futures: Collection[Future[Summary]], _seconds: float) -> None:
        limit = time.monotonic() + HANG  # only a defect reaches it
        while sum(not future.done() for future in futures) > pending and time.monotonic() < limit:
            time.sleep(0.002)

    return wait_for


def _ctx(identity: str = "ana@example.com") -> PortalContext:
    return PortalContext(Path(), cast("Any", None), identity=identity)


class Clock:
    """A clock that moves only when a test sets ``now``: no cache bucket ends between two collects by itself."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Counted(Panel):
    """A panel that counts its summaries and answers the identity it was asked for."""

    section, source = "work", "fake"

    def __init__(self, panel_id: str, state: str = "ok") -> None:
        self.id, self.title, self.state, self.calls = panel_id, panel_id.title(), state, 0
        self.lock = threading.Lock()

    def summary(self, ctx: PortalContext) -> Summary:
        with self.lock:
            self.calls += 1
            n = self.calls
        return Summary(self.state, 1, f"{ctx.identity} #{n}", self.source)


class Gated(Counted):
    """A panel whose summary waits for ``gate`` (an event, or a barrier every panel must reach together)."""

    def __init__(self, panel_id: str, gate: threading.Event | threading.Barrier) -> None:
        super().__init__(panel_id)
        self.gate = gate

    def summary(self, ctx: PortalContext) -> Summary:
        self.gate.wait(HANG)  # a barrier breaks (and raises) unless every panel reaches it at the same time
        return super().summary(ctx)


def test_every_panel_runs_at_the_same_time() -> None:
    barrier = threading.Barrier(5)
    panels = [Gated(f"p{i}", barrier) for i in range(5)]
    found = Summaries(Registry(panels)).collect(_ctx(), HANG)
    assert {p: found[p]["state"] for p in found} == {f"p{i}": "ok" for i in range(5)}
    assert not barrier.broken
    assert all(p.calls == 1 for p in panels)


def test_a_slow_panel_is_pending_within_the_deadline_and_cached_once_it_answers() -> None:
    gate = threading.Event()
    slow, fast = Gated("slow", gate), Counted("fast", "attention")
    summaries = Summaries(Registry([slow, fast]), clock=Clock(), wait_for=settle(1))
    found = summaries.collect(_ctx(), 0.2)
    assert found["slow"] == {
        "state": "unknown", "waiting": 0, "text": PENDING_TEXT, "source": "fake", "reason": "", "unread": True,
        "partial": False, "unset": False, "pending": True,
    }  # fmt: skip
    assert found["fast"]["state"] == "attention"
    assert "pending" not in found["fast"]
    gate.set()
    summaries.wait_for = settle(0)
    found = summaries.collect(_ctx(), HANG)
    assert found["slow"]["text"] == "ana@example.com #1"
    assert "pending" not in found["slow"]
    assert summaries.collect(_ctx(), HANG)["slow"]["text"] == "ana@example.com #1"
    assert (slow.calls, fast.calls) == (1, 1)  # the second and third collects are cache hits


def test_two_requests_during_a_cold_load_share_one_computation() -> None:
    gate = threading.Event()
    slow = Gated("slow", gate)
    summaries = Summaries(Registry([slow]), clock=Clock(), wait_for=settle(1))
    assert summaries.collect(_ctx(), 0.05)["slow"]["pending"]
    assert summaries.collect(_ctx(), 0.05)["slow"]["pending"]
    gate.set()
    summaries.wait_for = settle(0)
    assert summaries.collect(_ctx(), HANG)["slow"]["state"] == "ok"
    assert slow.calls == 1


def test_each_identity_has_its_own_summary() -> None:
    panel = Counted("queue")
    summaries = Summaries(Registry([panel]), clock=Clock())
    assert summaries.collect(_ctx("ana@example.com"), HANG)["queue"]["text"] == "ana@example.com #1"
    assert summaries.collect(_ctx("bo@example.com"), HANG)["queue"]["text"] == "bo@example.com #2"
    assert summaries.collect(_ctx("ana@example.com"), HANG)["queue"]["text"] == "ana@example.com #1"


def test_an_aged_summary_is_served_stale_and_refreshed_in_the_background() -> None:
    clock, jobs = Clock(), []
    panel = Counted("queue")
    summaries = Summaries(Registry([panel]), ttl=30, stale_seconds=600, clock=clock, spawn=lambda job: job())
    assert summaries.collect(_ctx(), HANG)["queue"]["text"] == "ana@example.com #1"
    clock.now = 31  # the next bucket: the entry is stale
    summaries.cache._spawn = jobs.append  # noqa: SLF001 - hold the background refresh to observe the stale answer
    assert summaries.collect(_ctx(), HANG)["queue"]["text"] == "ana@example.com #1"
    assert len(jobs) == 1
    assert panel.calls == 1
    jobs[0]()
    assert summaries.collect(_ctx(), HANG)["queue"]["text"] == "ana@example.com #2"


def test_a_slow_refresh_serves_the_summary_held_before() -> None:
    clock, gate = Clock(), threading.Event()
    gate.set()
    panel = Gated("slow", gate)
    summaries = Summaries(Registry([panel]), ttl=30, stale_seconds=60, clock=clock, wait_for=settle(1))
    assert summaries.collect(_ctx(), HANG)["slow"]["text"] == "ana@example.com #1"
    gate.clear()
    clock.now = 100  # past the stale window: computed again, and slow
    found = summaries.collect(_ctx(), 0.05)
    assert found["slow"]["text"] == "ana@example.com #1"
    assert "pending" not in found["slow"]
    gate.set()


def test_the_aggregate_takes_the_heaviest_state_and_the_waiting_count() -> None:
    gate = threading.Event()
    summaries = Summaries(Registry([Counted("a", "attention"), Counted("b"), Gated("c", gate)]), wait_for=settle(1))
    aggregate = summaries.aggregate(_ctx(), 0.2)
    assert aggregate["state"] == "attention"
    assert (aggregate["waiting"], aggregate["set_up"]) == (2, 3)  # one that still loads was asked
    assert [row["id"] for row in aggregate["panels"]] == ["a", "b", "c"]
    assert aggregate["panels"][2]["pending"] is True
    gate.set()


def test_warm_fills_the_cache_without_waiting_and_forget_drops_a_panel() -> None:
    gate = threading.Event()
    slow = Gated("slow", gate)
    summaries = Summaries(Registry([slow, Counted("fast")]), clock=Clock())
    summaries.warm(_ctx())  # returns although the slow panel is gated: a blocking warm would hang the test
    gate.set()
    assert summaries.collect(_ctx(), HANG)["slow"]["state"] == "ok"
    assert slow.calls == 1
    summaries.forget("slow")
    summaries.collect(_ctx(), HANG)
    assert slow.calls == 2

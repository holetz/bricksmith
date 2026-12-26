"""An invalidation ends the reach of what is in flight: a later read never gets, or finds kept, a value from before."""

from __future__ import annotations

import random
import threading
import time
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.app.cache import HIT, MISS, STALE, Key, ReadCache

if TYPE_CHECKING:
    from collections.abc import Callable

ANA, BO = Key("ana", "stability", "alerts"), Key("bo", "stability", "alerts")
#: Long enough that a test only reaches it on a defect; a held read is released by an event.
HANG = 10.0


class Source:
    """A value a person changes, and how many times it was read."""

    def __init__(self) -> None:
        self.value, self.reads = "old", 0

    def read(self) -> str:
        self.reads += 1
        return self.value


class Held:
    """A job that takes its result from ``work`` and then waits for :meth:`end`, on a thread of its own."""

    def __init__(self, work: Callable[[], Any]) -> None:
        self._work, self._taken, self._release = work, threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None
        self.out: Any = None

    def __call__(self) -> Any:  # noqa: ANN401 - the work's result
        try:
            return self._work()
        finally:
            self._taken.set()
            assert self._release.wait(HANG)

    def start(self, job: Callable[[], Any]) -> None:
        """Run ``job``, which calls this object, and return once it holds what it took."""

        def run() -> None:
            try:
                self.out = job()
            except RuntimeError as error:
                self.out = error

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()
        assert self._taken.wait(HANG)

    def end(self) -> Any:  # noqa: ANN401 - the job's result
        """Let the job go on, and return what it answered."""
        assert self._thread is not None
        self._release.set()
        self._thread.join(HANG)
        assert not self._thread.is_alive()
        return self.out


def _version() -> str:
    return "v1"


def _press(cache: ReadCache, identity: str = "ana") -> int:
    return cache.invalidate(lambda key: key.identity == identity, monitors=("stability",))


def _empty(cache: ReadCache) -> bool:
    return not cache._flights and not cache._refreshing  # noqa: SLF001 - what is in flight has no other reader


@pytest.mark.parametrize("released_first", [True, False])
def test_a_read_after_a_press_never_gets_the_read_in_flight(released_first: bool) -> None:  # noqa: FBT001
    cache, source = ReadCache(), Source()
    held = Held(source.read)
    held.start(lambda: cache.get(ANA, _version, held))
    source.value = "new"
    assert _press(cache) == 0  # nothing was held yet, so nothing is counted
    if released_first:
        assert held.end() == ("old", MISS)
    assert cache.get(ANA, _version, source.read) == ("new", MISS)
    assert held.end() == ("old", MISS)  # who asked before the press gets what was read for them
    assert cache.get(ANA, _version, source.read) == ("new", HIT)
    assert source.reads == 2
    assert _empty(cache)


def test_who_waited_before_the_press_shares_the_read_in_flight() -> None:
    cache, source = ReadCache(), Source()
    held = Held(source.read)
    held.start(lambda: cache.get(ANA, _version, held))
    joined, out = threading.Event(), []
    flight = cache._flights["read", ANA]  # noqa: SLF001 - the only sign that a second reader waits
    wait = flight.done.wait

    def waiting(timeout: float | None = None) -> bool:
        joined.set()
        return wait(timeout)

    flight.done.wait = waiting  # type: ignore[method-assign]
    waiter = threading.Thread(target=lambda: out.append(cache.get(ANA, _version, source.read)), daemon=True)
    waiter.start()
    assert joined.wait(HANG)
    source.value = "new"
    _press(cache)
    held.end()
    waiter.join(HANG)
    assert out == [("old", MISS)]
    assert source.reads == 1
    assert _empty(cache)


def test_a_read_that_fails_after_the_press_leaves_the_later_read_alone() -> None:
    cache, source = ReadCache(), Source()

    def fail() -> str:
        msg = "down"
        raise RuntimeError(msg)

    first, second = Held(fail), Held(source.read)
    first.start(lambda: cache.get(ANA, _version, first))
    _press(cache)
    second.start(lambda: cache.get(ANA, _version, second))
    assert isinstance(first.end(), RuntimeError)
    assert len(cache._flights) == 1  # noqa: SLF001 - the second read is still the one to join
    assert second.end() == ("old", MISS)
    assert cache.get(ANA, _version, source.read) == ("old", HIT)
    assert _empty(cache)


def test_a_press_during_the_second_read_ends_that_one_too() -> None:
    cache, source = ReadCache(), Source()
    first, second = Held(source.read), Held(source.read)
    first.start(lambda: cache.get(ANA, _version, first))
    source.value = "newer"
    _press(cache)
    second.start(lambda: cache.get(ANA, _version, second))
    source.value = "newest"
    _press(cache)
    assert cache.get(ANA, _version, source.read) == ("newest", MISS)
    assert (second.end(), first.end()) == (("newer", MISS), ("old", MISS))
    assert cache.get(ANA, _version, source.read) == ("newest", HIT)
    assert source.reads == 3  # one for the read before, and at most one for each press
    assert _empty(cache)


def test_a_version_probed_before_the_press_is_not_kept() -> None:
    cache, source = ReadCache(probe_seconds=1000), Source()
    versions = ["v1"]
    held = Held(lambda: versions[0])
    held.start(lambda: cache.get(ANA, held, source.read))
    versions[0], source.value = "v2", "new"
    _press(cache)
    probes: list[str] = []

    def probe() -> str:
        probes.append(versions[0])
        return versions[0]

    assert cache.get(ANA, probe, source.read) == ("new", MISS)
    held.end()
    assert cache.version("ana", "stability", probe) == "v2"
    assert probes == ["v2"]  # the later read probed for itself, and its version is the one kept
    assert cache.get(ANA, probe, source.read)[0] == "new"


def _stale(source: Source) -> tuple[ReadCache, list[Callable[[], None]], Callable[[], str]]:
    """Return a cache that holds "old" for ANA at a version that moved, its waiting refreshes and the probe."""
    jobs: list[Callable[[], None]] = []
    cache, versions = ReadCache(probe_seconds=0, clock=lambda: 0.0, spawn=jobs.append), ["v1"]
    cache.get(ANA, lambda: versions[0], source.read)
    versions[0] = "v2"
    return cache, jobs, lambda: versions[0]


@pytest.mark.parametrize("fails", [False, True])
def test_a_refresh_in_flight_at_the_press_neither_stores_nor_drops(fails: bool) -> None:  # noqa: FBT001
    source = Source()
    cache, jobs, probe = _stale(source)

    def refreshed() -> str:
        if fails:
            msg = "down"
            raise RuntimeError(msg)
        return source.read()

    held = Held(refreshed)
    assert cache.get(ANA, probe, held) == ("old", STALE)
    held.start(jobs[0])
    source.value = "new"
    _press(cache)
    assert cache.get(ANA, probe, source.read) == ("new", MISS)
    held.end()
    assert cache.get(ANA, probe, source.read) == ("new", HIT)
    assert cache.snapshot()["refresh_failures"] == int(fails)
    assert _empty(cache)


def test_stale_while_refresh_works_again_after_a_press_ended_a_refresh() -> None:
    source = Source()
    cache, jobs, probe = _stale(source)
    held = Held(source.read)
    cache.get(ANA, probe, held)
    held.start(jobs[0])
    _press(cache)
    cache.get(ANA, probe, source.read)
    source.value = "newer"
    assert cache.get(ANA, lambda: "v3", source.read) == ("old", STALE)
    assert len(jobs) == 2  # the refresh the press ended does not stand in the way of the next one
    held.end()
    assert cache.get(ANA, lambda: "v3", source.read) == ("old", STALE)
    assert len(jobs) == 2  # and its end does not free the place of the one that runs
    jobs[1]()
    assert cache.get(ANA, lambda: "v3", source.read) == ("newer", HIT)
    assert _empty(cache)


def test_a_refresh_whose_value_cannot_be_judged_leaves_nothing_behind() -> None:
    source = Source()
    cache, jobs, probe = _stale(source)

    def keep(_value: object) -> bool:
        msg = "no"
        raise RuntimeError(msg)

    cache.get(ANA, probe, source.read, keep)
    jobs[0]()
    assert _empty(cache)
    assert len(cache) == 0


def test_another_identitys_read_in_flight_stays_shared_and_stored() -> None:
    cache, source = ReadCache(), Source()
    held = Held(source.read)
    held.start(lambda: cache.get(BO, _version, held))
    _press(cache, "ana")
    assert list(cache._flights) == [("read", BO)]  # noqa: SLF001 - a later read of bo still joins it
    assert held.end() == ("old", MISS)
    assert cache.get(BO, _version, source.read) == ("old", HIT)
    assert source.reads == 1


def test_no_lock_is_held_while_a_source_is_read() -> None:
    cache, source = ReadCache(), Source()
    held = Held(source.read)
    held.start(lambda: cache.get(ANA, _version, held))
    assert not cache._lock.locked()  # noqa: SLF001 - the claim itself
    assert cache.get(BO, _version, source.read) == ("old", MISS)
    held.end()


class Crowd:
    """Readers and pressers of three people at once; the source is a counter that each press moves first."""

    def __init__(self) -> None:
        self.cache = ReadCache(max_age=1000, probe_seconds=0.0005, stale_seconds=1000, spawn=self._spawn)
        self.refreshes: list[threading.Thread] = []
        self.wrong: list[tuple[int, int]] = []
        self._guard, self._now = threading.Lock(), 0
        self._pressed: dict[str, int] = {"ana": 0, "bo": 0, "cy": 0}
        self._keys = [Key(who, "stability", read) for who in self._pressed for read in ("alerts", "status")]

    def _spawn(self, job: Callable[[], None]) -> None:
        thread = threading.Thread(target=job, daemon=True)  # a local name: 16 threads append to the same list
        thread.start()
        self.refreshes.append(thread)

    def _press(self, who: str) -> None:
        with self._guard:
            self._now += 1
            moved = self._now
        _press(self.cache, who)
        with self._guard:
            self._pressed[who] = max(self._pressed[who], moved)

    def _read(self, key: Key, seconds: float, *, fails: bool) -> None:
        def compute() -> int:
            taken = self._now
            time.sleep(seconds)  # under a millisecond, to mix the order; no assertion depends on how long
            if fails:
                msg = "down"
                raise RuntimeError(msg)
            return taken

        floor = self._pressed[key.identity]
        try:
            value, _how = self.cache.get(key, lambda: self._now // 3, compute)
        except RuntimeError:
            return
        if value < floor:
            self.wrong.append((value, floor))

    def work(self, seed: int) -> None:
        """Do 150 presses and reads in an order of its own."""
        dice = random.Random(seed)  # noqa: S311 - a schedule, not a secret
        for _ in range(150):
            key = dice.choice(self._keys)
            if dice.random() < 0.2:
                self._press(key.identity)
            else:
                self._read(key, dice.random() / 2000, fails=dice.random() < 0.05)


def test_no_answer_is_older_than_the_last_press_before_it_started() -> None:
    crowd = Crowd()
    threads = [threading.Thread(target=crowd.work, args=(seed,), daemon=True) for seed in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    for thread in crowd.refreshes:
        thread.join(HANG)
    assert not any(thread.is_alive() for thread in [*threads, *crowd.refreshes])
    assert crowd.wrong == []
    assert _empty(crowd.cache)

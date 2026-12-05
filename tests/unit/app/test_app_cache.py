"""The read cache: keys per identity, version probe, LRU, expiry, stale-while-revalidate, invalidation."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.app.cache import HIT, MISS, STALE, Key, ReadCache

if TYPE_CHECKING:
    from collections.abc import Callable


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _Source:
    """A version and a counter of computations, the two things a read cost depends on."""

    def __init__(self) -> None:
        self.version, self.probes, self.computed = "v1", 0, 0

    def probe(self) -> str:
        self.probes += 1
        return self.version

    def compute(self) -> dict[str, str]:
        self.computed += 1
        return {"version": self.version, "n": str(self.computed)}


def _cache(clock: _Clock, jobs: list[Callable[[], None]] | None = None, **kwargs: float) -> ReadCache:
    spawn = jobs.append if jobs is not None else (lambda job: job())
    return ReadCache(clock=clock, spawn=spawn, **kwargs)  # pyright: ignore[reportArgumentType]


def _key(identity: str = "ana@x", read: str = "alerts", entity: str = "", monitor: str = "stability") -> Key:
    return Key(identity, monitor, read, entity)


def test_a_second_read_is_a_hit_and_computes_nothing() -> None:
    clock, source = _Clock(), _Source()
    cache = _cache(clock)
    assert cache.get(_key(), source.probe, source.compute)[1] == MISS
    value, how = cache.get(_key(), source.probe, source.compute)
    assert how == HIT and value["n"] == "1" and source.computed == 1


def test_each_identity_has_its_own_entry() -> None:
    clock, source = _Clock(), _Source()
    cache = _cache(clock)
    cache.get(_key("ana@x"), source.probe, source.compute)
    _, how = cache.get(_key("bob@x"), source.probe, source.compute)
    assert how == MISS and source.computed == 2 and len(cache) == 2


def test_the_version_is_probed_at_most_once_per_interval_per_identity_and_monitor() -> None:
    clock, source = _Clock(), _Source()
    cache = _cache(clock, probe_seconds=5)
    for _ in range(4):
        cache.get(_key(), source.probe, source.compute)
    cache.get(_key(read="status"), source.probe, source.compute)
    assert source.probes == 1
    cache.get(_key("bob@x"), source.probe, source.compute)
    assert source.probes == 2  # another identity probes for itself
    clock.now = 6
    cache.get(_key(), source.probe, source.compute)
    assert source.probes == 3


def test_a_moved_version_serves_the_stale_value_and_refreshes_it_once() -> None:
    clock, source, jobs = _Clock(), _Source(), []
    cache = _cache(clock, jobs, probe_seconds=1, stale_seconds=60)
    cache.get(_key(), source.probe, source.compute)
    source.version, clock.now = "v2", 2
    value, how = cache.get(_key(), source.probe, source.compute)
    assert how == STALE and value["version"] == "v1" and len(jobs) == 1
    value, how = cache.get(_key(), source.probe, source.compute)
    assert how == STALE and value["version"] == "v1" and source.computed == 1  # served stale, never recomputed inline
    assert len(jobs) == 1  # one refresh per key while it runs
    jobs[0]()
    value, how = cache.get(_key(), source.probe, source.compute)
    assert how == HIT and value["version"] == "v2"


def test_an_entry_older_than_the_stale_window_is_computed_again() -> None:
    clock, source = _Clock(), _Source()
    cache = _cache(clock, probe_seconds=1, stale_seconds=10)
    cache.get(_key(), source.probe, source.compute)
    source.version, clock.now = "v2", 30
    value, how = cache.get(_key(), source.probe, source.compute)
    assert how == MISS and value["version"] == "v2"


def test_an_entry_past_its_age_is_computed_again_even_at_the_same_version() -> None:
    clock, source = _Clock(), _Source()
    cache = _cache(clock, probe_seconds=1, max_age=10)
    cache.get(_key(), source.probe, source.compute)
    clock.now = 11
    assert cache.get(_key(), source.probe, source.compute)[1] == MISS


def test_a_failed_refresh_drops_the_entry_and_is_counted() -> None:
    clock, source, jobs = _Clock(), _Source(), []
    cache = _cache(clock, jobs, probe_seconds=1)
    cache.get(_key(), source.probe, source.compute)
    source.version, clock.now = "v2", 2

    def boom() -> dict[str, str]:
        msg = "warehouse down"
        raise RuntimeError(msg)

    cache.get(_key(), source.probe, boom)
    jobs[0]()
    assert len(cache) == 0 and cache.snapshot()["refresh_failures"] == 1
    assert cache.get(_key(), source.probe, source.compute)[1] == MISS


def test_the_least_recently_used_entry_goes_first_at_the_cap() -> None:
    clock, source = _Clock(), _Source()
    cache = _cache(clock, max_entries=2)
    a, b, c = _key(entity="a"), _key(entity="b"), _key(entity="c")
    cache.get(a, source.probe, source.compute)
    cache.get(b, source.probe, source.compute)
    cache.get(a, source.probe, source.compute)  # a is now the most recent
    cache.get(c, source.probe, source.compute)  # evicts b
    assert cache.get(a, source.probe, source.compute)[1] == HIT
    assert cache.get(b, source.probe, source.compute)[1] == MISS
    assert cache.snapshot()["evictions"] >= 1


def test_invalidate_drops_exactly_the_selected_keys_and_forces_a_new_probe() -> None:
    clock, source = _Clock(), _Source()
    cache = _cache(clock, probe_seconds=100)
    keys = [_key(entity="orders"), _key("bob@x", entity="orders"), _key(entity="items"), _key(monitor="model")]
    for key in keys:
        cache.get(key, source.probe, source.compute)
    probes = source.probes
    dropped = cache.invalidate(lambda k: k.monitor == "stability" and k.entity == "orders")
    assert dropped == 2 and len(cache) == 2
    assert cache.get(keys[2], source.probe, source.compute)[1] == HIT
    assert cache.get(keys[3], source.probe, source.compute)[1] == HIT
    assert cache.get(keys[0], source.probe, source.compute)[1] == MISS
    assert source.probes > probes  # the stability version was forgotten, the model one was not


def test_invalidate_forgets_the_version_of_named_monitors_even_when_no_key_matches() -> None:
    clock, source = _Clock(), _Source()
    cache = _cache(clock, probe_seconds=100)
    cache.get(_key(), source.probe, source.compute)
    assert cache.invalidate(lambda _k: False, monitors=("stability",)) == 0
    before = source.probes
    cache.get(_key(), source.probe, source.compute)
    assert source.probes == before + 1


def test_the_metrics_count_hits_stale_misses_and_the_rate() -> None:
    clock, source = _Clock(), _Source()
    cache = _cache(clock)
    assert cache.snapshot()["hit_rate"] == 0.0
    for _ in range(4):
        cache.get(_key(), source.probe, source.compute)
    stats = cache.snapshot()
    assert (stats["hits"], stats["misses"], stats["entries"]) == (3, 1, 1)
    assert stats["hit_rate"] == 0.75

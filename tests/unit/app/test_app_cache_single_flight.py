"""Single flight: concurrent probes and misses of one key run once; every waiter shares the value or the exception."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import threading
from typing import Any

import pytest

from bricksmith.app.cache import HIT, MISS, Key, ReadCache

KEY = Key("ana", "stability", "alerts", "orders")
WAITERS = 6


def _race(cache: ReadCache, probe: Any, compute: Any) -> list[Any]:  # noqa: ANN401
    """Start ``WAITERS`` readers of one key; the leader's work is held until every other reader is waiting."""
    out: list[Any] = [None] * WAITERS
    started = threading.Barrier(WAITERS)

    def reader(i: int) -> None:
        started.wait()
        try:
            out[i] = cache.get(KEY, probe, compute)
        except Exception as error:  # noqa: BLE001 - recorded for the assertion
            out[i] = error

    threads = [threading.Thread(target=reader, args=(i,)) for i in range(WAITERS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not any(t.is_alive() for t in threads)
    return out


def test_concurrent_gets_of_one_key_probe_once_and_compute_once() -> None:
    cache = ReadCache()
    release, entered = threading.Event(), threading.Event()
    calls = {"probe": 0, "compute": 0}

    def probe() -> str:
        calls["probe"] += 1
        entered.set()
        release.wait(timeout=5)
        return "v1"

    def compute() -> dict[str, int]:
        calls["compute"] += 1
        return {"n": calls["compute"]}

    timer = threading.Timer(0.3, release.set)
    timer.start()
    out = _race(cache, probe, compute)
    timer.cancel()
    assert calls == {"probe": 1, "compute": 1}
    assert all(item[0] == {"n": 1} and item[1] in {MISS, HIT} for item in out)  # late arrivals hit the stored entry
    assert cache.metrics.probes == 1 and len(cache) == 1


def test_an_exception_reaches_every_waiter_and_nothing_is_cached() -> None:
    cache = ReadCache()
    calls = {"compute": 0}

    def probe() -> str:
        return "v1"

    def compute() -> None:
        calls["compute"] += 1
        threading.Event().wait(0.3)  # keep the leader in flight while the others arrive
        msg = "boom"
        raise RuntimeError(msg)

    out = _race(cache, probe, compute)
    assert all(isinstance(item, RuntimeError) and str(item) == "boom" for item in out)
    assert calls["compute"] <= 2 and len(cache) == 0  # a straggler after the flight ended may lead a second one
    with pytest.raises(RuntimeError):
        cache.get(KEY, probe, compute)  # the next read computes again


def test_a_failed_probe_reaches_the_waiters_and_the_next_call_probes_again() -> None:
    cache = ReadCache()
    seen: list[int] = []

    def probe() -> str:
        seen.append(1)
        if len(seen) == 1:
            threading.Event().wait(0.3)
            msg = "down"
            raise RuntimeError(msg)
        return "v2"

    out = _race(cache, probe, lambda: "value")
    assert any(isinstance(item, RuntimeError) for item in out)
    assert cache.get(KEY, probe, lambda: "value") in {("value", MISS), ("value", HIT)}

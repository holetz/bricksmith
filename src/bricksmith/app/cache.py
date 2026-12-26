"""An in-memory read cache for the monitoring app: per identity, versioned by a cheap probe, bounded by an LRU.

A read is keyed by :class:`Key` (who asked, which monitor, which read, which entity, which parameters), so a user never
reads another user's entry. Each entry carries the *data version* it was computed at. The version of a monitor comes
from a probe the caller supplies (the latest finished run and the latest decision); it is asked at most every
``probe_seconds`` per identity and monitor, never per request. A hit needs the same version and an age within
``max_age``. An entry whose version moved but whose age is within ``stale_seconds`` is served flagged ``stale`` and
refreshed in the background, by one refresh at a time; reads that arrive while it runs get the same stale value
(stale-while-revalidate). Concurrent probes of one identity and monitor, and
concurrent misses of one key, are coalesced (single flight): one caller probes or computes and the others wait for
the same value, or the same exception, so a page's parallel reads of one entity pay one probe and one computation
each. A write drops exactly the keys it can change (:meth:`ReadCache.invalidate`) and forgets the probed version of
their monitor, so the next read looks again. It also ends the reach of what was on its way for them: a later read never
joins a read or a probe that began before, and what those bring, like a refresh, is given to who waited and not kept.

Pure: no web framework and no client; the app wires the probe and the computation.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Hashable, Iterable

#: The header a person's "Read again" sends, with one id for every read the press causes.
READ_AGAIN = "x-read-again"
HIT = "hit"
STALE = "stale"
MISS = "miss"


@dataclass(frozen=True)
class Key:
    """What identifies a cached read: the caller, the monitor, the read, the entity and the query parameters."""

    identity: str
    monitor: str
    read: str
    entity: str = ""
    params: tuple[tuple[str, str], ...] = ()


@dataclass
class _Entry:
    value: Any
    version: Hashable
    stored_at: float


@dataclass
class Metrics:
    """The counters of a cache; ``rate`` is the share of reads answered without waiting (hits and stale hits)."""

    hits: int = 0
    stale: int = 0
    misses: int = 0
    evictions: int = 0
    invalidations: int = 0
    refresh_failures: int = 0
    probes: int = 0

    def payload(self, entries: int) -> dict[str, Any]:
        """Return the counters, the entries held and the hit rate (0 when nothing was read)."""
        reads = self.hits + self.stale + self.misses
        return {
            "hits": self.hits,
            "stale": self.stale,
            "misses": self.misses,
            "evictions": self.evictions,
            "invalidations": self.invalidations,
            "refresh_failures": self.refresh_failures,
            "probes": self.probes,
            "entries": entries,
            "hit_rate": round((self.hits + self.stale) / reads, 4) if reads else 0.0,
        }


class _Flight:
    """One computation in progress: its waiters block on ``done`` and read the leader's ``value`` or ``error``."""

    def __init__(self) -> None:
        self.done = threading.Event()
        self.value: Any = None
        self.error: BaseException | None = None


class Presses:
    """The last "Read again" seen under each key, so that one press drops what it covers once, whatever it reads."""

    def __init__(self) -> None:
        """Start with no press seen."""
        self._last: dict[Hashable, str] = {}
        self._lock = threading.Lock()

    def once(self, key: Hashable, mark: str, drop: Callable[[], object]) -> bool:
        """Run ``drop`` when ``mark`` is a press not seen under ``key``, and say so; an empty mark is no press.

        The drop happens under the lock, so a parallel read with the same mark never finds the old entry.
        """
        mark = mark[:64]
        if not mark:
            return False
        with self._lock:
            if self._last.get(key) == mark:
                return False
            self._last[key] = mark
            drop()
        return True


def _thread(job: Callable[[], None]) -> None:
    threading.Thread(target=job, daemon=True).start()


class ReadCache:
    """A bounded LRU of reads, versioned by a probe; thread-safe (the app answers requests from a thread pool)."""

    def __init__(  # noqa: PLR0913 - one keyword per tunable of the cache
        self,
        *,
        max_entries: int = 512,
        probe_seconds: float = 5.0,
        max_age: float = 300.0,
        stale_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        spawn: Callable[[Callable[[], None]], None] = _thread,
    ) -> None:
        """Bind the size cap, how often a version is probed, how long an entry lives, the stale window and the clock."""
        self.max_entries, self.probe_seconds = max(1, max_entries), probe_seconds
        self.max_age, self.stale_seconds = max_age, stale_seconds
        self._clock, self._spawn = clock, spawn
        self._entries: OrderedDict[Key, _Entry] = OrderedDict()
        self._versions: dict[tuple[str, str], tuple[Hashable, float]] = {}
        #: The background refresh of each key, by a token of its own: one that lost its place here stores nothing.
        self._refreshing: dict[Key, object] = {}
        #: What is on its way, by ``("probe", identity, monitor)`` or ``("read", key)``; one that left keeps nothing.
        self._flights: dict[tuple[Any, ...], _Flight] = {}
        self._lock = threading.Lock()
        self.metrics = Metrics()

    def __len__(self) -> int:
        """Return how many reads are held."""
        with self._lock:
            return len(self._entries)

    def version(self, identity: str, monitor: str, probe: Callable[[], Hashable]) -> Hashable:
        """Return a monitor's data version for an identity, probing only when the last answer is too old."""
        now = self._clock()
        with self._lock:
            known = self._versions.get((identity, monitor))
            if known is not None and now - known[1] < self.probe_seconds:
                return known[0]

        def look() -> Hashable:
            found = probe()  # outside the lock: a probe is a warehouse round trip
            with self._lock:
                self.metrics.probes += 1
            return found

        def land(found: Hashable) -> None:
            self._versions[identity, monitor] = (found, self._clock())

        return self._single(("probe", identity, monitor), look, land)

    def get(
        self,
        key: Key,
        probe: Callable[[], Hashable],
        compute: Callable[[], Any],
        keep: Callable[[Any], bool] = lambda _value: True,
    ) -> tuple[Any, str]:
        """Return ``(value, how)``: from the cache (``hit``, ``stale``) or computed (``miss``).

        A computed value that ``keep`` refuses is returned and not held, so the next read computes again.
        """
        version = self.version(key.identity, key.monitor, probe)
        held = self._held(key, version)
        if held is not None:
            value, how, token = held
            if token is not None:  # outside the lock: a refresh stores under it
                self._spawn(lambda: self._refresh(key, token, version, compute, keep))
            return value, how

        def build() -> tuple[Any, bool]:
            value = compute()
            return value, keep(value)

        def land(built: tuple[Any, bool]) -> None:
            if built[1]:
                self._store(key, built[0], version)

        return self._single(("read", key), build, land)[0], MISS

    def _held(self, key: Key, version: Hashable) -> tuple[Any, str, object | None] | None:
        """Return ``(value, how, token)`` for what may be served at ``version``, or ``None`` for a miss; count it.

        ``token`` is there when the entry is stale and the caller has to start its refresh.
        """
        now = self._clock()
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                age = now - entry.stored_at
                if entry.version == version and age <= self.max_age:
                    self._entries.move_to_end(key)
                    self.metrics.hits += 1
                    return entry.value, HIT, None
                if entry.version != version and age <= self.stale_seconds:
                    token = None
                    if key not in self._refreshing:
                        token = self._refreshing[key] = object()
                    self.metrics.stale += 1
                    return entry.value, STALE, token
                del self._entries[key]
            self.metrics.misses += 1
            return None

    def peek(self, key: Key) -> tuple[bool, Any]:
        """Return ``(found, value)`` for what is held under ``key``, whatever its version or age; never computes."""
        with self._lock:
            entry = self._entries.get(key)
            return (False, None) if entry is None else (True, entry.value)

    def _single[T](self, flight_key: tuple[Any, ...], work: Callable[[], T], land: Callable[[T], None]) -> T:
        """Run ``work`` once per ``flight_key`` at a time: concurrent callers wait for its value or its exception.

        ``land`` keeps the value, under the lock, unless :meth:`invalidate` took the flight off the table meanwhile.
        """
        with self._lock:
            flight = self._flights.get(flight_key)
            leader = flight is None
            if flight is None:
                flight = self._flights[flight_key] = _Flight()
        if not leader:
            flight.done.wait()
            if flight.error is not None:
                raise flight.error
            return flight.value
        try:
            value = flight.value = work()
        except BaseException as error:
            flight.error = error
            raise
        finally:
            with self._lock:
                if self._flights.get(flight_key) is flight:
                    del self._flights[flight_key]
                    if flight.error is None:
                        land(flight.value)
            flight.done.set()
        return value

    def _refresh(
        self, key: Key, token: object, version: Hashable, compute: Callable[[], Any], keep: Callable[[Any], bool]
    ) -> None:
        """Replace the stale entry of ``key``, or drop it when the refresh failed, while ``token`` is its refresh."""
        value, kept, failed = None, False, False
        try:
            value = compute()
            kept = keep(value)
        except Exception:  # noqa: BLE001 - a failed refresh drops the entry; the next read computes and reports
            failed = True
        with self._lock:
            self.metrics.refresh_failures += failed
            if self._refreshing.get(key) is not token:
                return
            del self._refreshing[key]
            if kept:
                self._store(key, value, version)
            else:
                self._entries.pop(key, None)

    def _store(self, key: Key, value: object, version: Hashable) -> None:
        """Hold a value; the caller holds the lock."""
        self._entries[key] = _Entry(value, version, self._clock())
        self._entries.move_to_end(key)
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)
            self.metrics.evictions += 1

    def invalidate(self, match: Callable[[Key], bool], *, monitors: Iterable[str] = ()) -> int:
        """Drop the keys ``match`` selects (any identity's), forget ``monitors``' probed versions; return the count.

        Their reads, refreshes and probes on their way leave the tables: they answer who waits and nobody after.
        """
        forgotten = set(monitors)
        with self._lock:
            doomed = [k for k in self._entries if match(k)]
            for key in doomed:
                del self._entries[key]
            reads = [k[1] for k in self._flights if k[0] == "read" and match(k[1])]
            for key in reads:
                del self._flights["read", key]
            refreshes = [k for k in self._refreshing if match(k)]
            for key in refreshes:
                del self._refreshing[key]
            forgotten |= {k.monitor for k in (*doomed, *reads, *refreshes)}
            for probe in [k for k in self._flights if k[0] == "probe" and k[2] in forgotten]:
                del self._flights[probe]
            for pair in [p for p in self._versions if p[1] in forgotten]:
                del self._versions[pair]
            self.metrics.invalidations += len(doomed)
            return len(doomed)

    def snapshot(self) -> dict[str, Any]:
        """Return the metrics, for the app's metrics route."""
        with self._lock:
            return self.metrics.payload(len(self._entries))


__all__ = ["HIT", "MISS", "READ_AGAIN", "STALE", "Key", "Metrics", "Presses", "ReadCache"]

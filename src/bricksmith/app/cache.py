"""An in-memory read cache for the monitoring app: per identity, versioned by a cheap probe, bounded by an LRU.

A read is keyed by :class:`Key` (who asked, which monitor, which read, which entity, which parameters), so a user never
reads another user's entry. Each entry carries the *data version* it was computed at. The version of a monitor comes
from a probe the caller supplies (the latest finished run and the latest decision); it is asked at most every
``probe_seconds`` per identity and monitor, never per request. A hit needs the same version and an age within
``max_age``. An entry whose version moved but whose age is within ``stale_seconds`` is served once, flagged ``stale``,
and refreshed in the background (stale-while-revalidate). A write drops exactly the keys it can change
(:meth:`ReadCache.invalidate`) and forgets the probed version of their monitor, so the next read looks again.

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
        self._refreshing: set[Key] = set()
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
        found = probe()  # outside the lock: a probe is a warehouse round trip
        with self._lock:
            self.metrics.probes += 1
            self._versions[identity, monitor] = (found, self._clock())
        return found

    def get(self, key: Key, probe: Callable[[], Hashable], compute: Callable[[], Any]) -> tuple[Any, str]:
        """Return ``(value, how)``: from the cache (``hit``, ``stale``) or computed (``miss``)."""
        version = self.version(key.identity, key.monitor, probe)
        now = self._clock()
        stale: Any = None
        serve_stale = False
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                age = now - entry.stored_at
                if entry.version == version and age <= self.max_age:
                    self._entries.move_to_end(key)
                    self.metrics.hits += 1
                    return entry.value, HIT
                if entry.version != version and age <= self.stale_seconds and key not in self._refreshing:
                    self._refreshing.add(key)
                    self.metrics.stale += 1
                    stale, serve_stale = entry.value, True
                else:
                    self._entries.pop(key, None)
            if not serve_stale:
                self.metrics.misses += 1
        if serve_stale:
            self._spawn(lambda: self._refresh(key, version, compute))  # outside the lock: a refresh stores under it
            return stale, STALE
        value = compute()
        self._store(key, value, version)
        return value, MISS

    def _refresh(self, key: Key, version: Hashable, compute: Callable[[], Any]) -> None:
        try:
            value = compute()
        except Exception:  # noqa: BLE001 - a failed refresh drops the entry; the next read computes and reports
            with self._lock:
                self.metrics.refresh_failures += 1
                self._entries.pop(key, None)
                self._refreshing.discard(key)
            return
        self._store(key, value, version)
        with self._lock:
            self._refreshing.discard(key)

    def _store(self, key: Key, value: object, version: Hashable) -> None:
        with self._lock:
            self._entries[key] = _Entry(value, version, self._clock())
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)
                self.metrics.evictions += 1

    def invalidate(self, match: Callable[[Key], bool], *, monitors: Iterable[str] = ()) -> int:
        """Drop the keys ``match`` selects (any identity's), forget ``monitors``' probed versions; return the count."""
        forgotten = set(monitors)
        with self._lock:
            doomed = [k for k in self._entries if match(k)]
            for key in doomed:
                del self._entries[key]
            forgotten |= {k.monitor for k in doomed}
            for pair in [p for p in self._versions if p[1] in forgotten]:
                del self._versions[pair]
            self.metrics.invalidations += len(doomed)
            return len(doomed)

    def snapshot(self) -> dict[str, Any]:
        """Return the metrics, for the app's metrics route."""
        with self._lock:
            return self.metrics.payload(len(self._entries))


__all__ = ["HIT", "MISS", "STALE", "Key", "Metrics", "ReadCache"]

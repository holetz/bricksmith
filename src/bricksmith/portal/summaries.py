"""The panels' summaries, computed concurrently under one deadline and cached per identity with stale-while-refresh.

A cold summary can take tens of seconds (a data panel may start a warehouse), so neither the panel list nor the tray's
aggregate waits for one slow panel: :meth:`Summaries.collect` starts every panel's summary at once, each on a daemon
thread, and waits for them until one deadline. A panel that has not answered by then is reported with the last summary
held for it, or as *pending* (:func:`pending`: ``unknown``, a line of text, no reason) when none is held, and its
computation goes on and lands in the cache for the next request.

The cache is a :class:`bricksmith.app.cache.ReadCache` of its own, keyed by identity and panel, whose version is a time
bucket of ``ttl`` seconds: inside the bucket an entry is a hit; past it the entry is served stale once and refreshed in
the background; past ``stale_seconds`` it is computed again. Its single flight makes concurrent requests share one
computation per panel and identity.

A person's "Read again" (:meth:`Summaries.renew`) moves the caller's version too: what is held is shown at once, marked
*pending* until the summary computed after the press lands, so the shell asks again instead of showing it as new.

Pure: no web framework; the server wires it.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import Future, wait
from typing import TYPE_CHECKING, Any

from bricksmith.app.cache import Key, ReadCache
from bricksmith.portal.panel import Summary, heaviest

if TYPE_CHECKING:
    from collections.abc import Callable, Collection

    from bricksmith.portal.panel import Panel, PortalContext
    from bricksmith.portal.registry import Registry

#: The read name of a panel's summary in the cache's key.
READ = "summary"
PENDING_TEXT = "the summary is still loading"


def pending(panel: Panel) -> Summary:
    """Return the summary of a panel that has not answered yet: ``unknown`` with a line of text and no reason."""
    return Summary("unknown", text=PENDING_TEXT, source=panel.source, unread=True)


def _thread(job: Callable[[], None]) -> None:
    threading.Thread(target=job, daemon=True, name="portal-summary").start()


class Summaries:
    """Every panel's summary for one caller, without ever waiting past a deadline for a slow panel."""

    #: How long the panel list waits for summaries it does not hold.
    panels_wait: float = 0.25
    #: How long the tray's aggregate waits.
    summary_wait: float = 1.5

    def __init__(  # noqa: PLR0913 - one keyword per tunable
        self,
        registry: Registry,
        *,
        ttl: float = 30.0,
        stale_seconds: float = 600.0,
        max_entries: int = 512,
        clock: Callable[[], float] = time.monotonic,
        spawn: Callable[[Callable[[], None]], None] = _thread,
        wait_for: Callable[[Collection[Future[Summary]], float], object] = wait,
    ) -> None:
        """Bind the registry, how long a summary is fresh, how long it may be served stale, the clock and the wait."""
        self.registry, self.ttl, self.wait_for = registry, ttl, wait_for
        self._clock, self._spawn = clock, spawn
        #: How many times each identity asked to read again; the cache holds each summary with the count it began at.
        self._asked: dict[str, int] = {}
        self.cache = ReadCache(
            max_entries=max_entries, probe_seconds=0.0, max_age=stale_seconds, stale_seconds=stale_seconds,
            clock=clock, spawn=spawn,
        )  # fmt: skip

    def _bucket(self) -> int:
        return int(self._clock() // self.ttl)

    def start(self, ctx: PortalContext) -> list[tuple[Panel, Future[Any], tuple[bool, Any]]]:
        """Start (or join) every panel's summary for ``ctx``; return each panel, its future and what was held before.

        The future's value and the held one are ``(asked, summary)``: how many times the caller had asked to read again
        when the summary began.
        """
        started = []
        asked = self._asked.get(ctx.identity, 0)
        for panel in self.registry.panels:
            key = Key(ctx.identity, panel.id, READ)
            held = self.cache.peek(key)
            future: Future[Any] = Future()

            def run(panel: Panel = panel, key: Key = key, future: Future[Any] = future) -> None:
                try:
                    value, _how = self.cache.get(
                        key, lambda: (self._bucket(), asked), lambda: (asked, self.registry.summary(panel, ctx))
                    )
                except BaseException as error:  # noqa: BLE001 - handed to the waiter, which reports the panel pending
                    future.set_exception(error)
                else:
                    future.set_result(value)

            self._spawn(run)
            started.append((panel, future, held))
        return started

    def collect(self, ctx: PortalContext, wait_seconds: float) -> dict[str, dict[str, Any]]:
        """Return each panel's summary payload by id, waiting at most ``wait_seconds`` for those not yet computed.

        A payload computed in time is the panel's summary; one that is not is the summary held before (stale), or
        :func:`pending` with ``pending: true`` when nothing is held. After :meth:`renew`, a summary computed before the
        press also carries ``pending: true``.
        """
        asked = self._asked.get(ctx.identity, 0)
        started = self.start(ctx)
        self.wait_for([future for _, future, _ in started], wait_seconds)
        found: dict[str, dict[str, Any]] = {}
        for panel, future, (held, value) in started:
            answered = future.done() and future.exception() is None
            began, summary = future.result() if answered else value if held else (-1, pending(panel))
            found[panel.id] = {**summary.payload(), **({"pending": True} if began < asked else {})}
        return found

    def warm(self, ctx: PortalContext) -> None:
        """Start every panel's summary for ``ctx`` in the background and return at once."""
        self.start(ctx)

    def renew(self, identity: str) -> None:
        """Compute every summary of ``identity`` again at the next collect; the ones held are shown meanwhile."""
        self._asked[identity] = self._asked.get(identity, 0) + 1

    def forget(self, panel_id: str) -> None:
        """Drop every identity's cached summary of ``panel_id`` (after a write that may change it)."""
        self.cache.invalidate(lambda key: key.monitor == panel_id, monitors=(panel_id,))

    def aggregate(self, ctx: PortalContext, wait_seconds: float) -> dict[str, Any]:
        """Return what the tray reads: the heaviest state, the items waiting in all, and each panel's summary."""
        found = self.collect(ctx, wait_seconds)
        rows = [{"id": p.id, "title": p.title, **found[p.id]} for p in self.registry.panels]
        return {
            "state": heaviest([r["state"] for r in rows]),
            "waiting": sum(r["waiting"] for r in rows),
            "panels": rows,
        }


__all__ = ["PENDING_TEXT", "READ", "Summaries", "pending"]

"""The registry of the portal's panels: the built-ins, then the entry points of ``bricksmith.portal.panels``.

A built-in is one module path in :data:`BUILTINS` whose module exposes ``PANEL``; adding a panel is one line here and
two new files (the module and its screen), so work on different panels never edits the same file. A project adds
panels through the entry point group :data:`ENTRY_POINTS`; an entry point may name a :class:`Panel` instance, a
:class:`Panel` subclass or a module exposing ``PANEL``.

Nothing a panel does breaks the portal. A panel that fails to load, breaks the contract or repeats an id becomes a
placeholder in state ``unknown`` carrying the reason; a panel that is not available, or whose summary, inbox or read
raises, answers ``unknown`` with the reason.
"""

from __future__ import annotations

import importlib
import logging
import traceback
from importlib.metadata import entry_points
from typing import TYPE_CHECKING, Any

from bricksmith.portal.panel import SECTIONS, Panel, Summary, check, heaviest, weight
from bricksmith.portal.reasons import short_reason

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from bricksmith.portal.panel import PortalContext

BUILTINS: tuple[str, ...] = (
    "bricksmith.portal.panels.home",
    "bricksmith.portal.panels.about",
    "bricksmith.portal.panels.stability",
    "bricksmith.portal.panels.model_monitoring",
    "bricksmith.portal.panels.models",
    "bricksmith.portal.panels.tasks",
    "bricksmith.portal.panels.jobs",
    "bricksmith.portal.panels.runs",
    "bricksmith.portal.panels.portfolio",
    "bricksmith.portal.panels.sessions",
    "bricksmith.portal.panels.quality",
    "bricksmith.portal.panels.bi",
    "bricksmith.portal.panels.genie",
    "bricksmith.portal.panels.costs",
    "bricksmith.portal.panels.settings",
    "bricksmith.portal.panels.help",
    "bricksmith.portal.panels.states",
)
ENTRY_POINTS = "bricksmith.portal.panels"
LOG = logging.getLogger("bricksmith.portal")


class Unavailable(Exception):  # noqa: N818 - a signal carrying the reason a panel cannot answer
    """A panel cannot answer: the reason is shown to the user beside the ``unknown`` state."""


class Broken(Panel):
    """The placeholder of a panel that could not be loaded: always ``unknown`` with the reason."""

    def __init__(self, panel_id: str, reason: str) -> None:
        """Keep the id (or the entry point's name) and why it failed."""
        self.id, self.title, self.section, self.order, self.reason = panel_id, panel_id, "support", 1000, reason

    def available(self, ctx: PortalContext) -> str | None:  # noqa: ARG002 - always broken
        """Return the load failure."""
        return self.reason


def _from(loaded: object) -> object:
    """Return the panel an entry point or a module names: an instance, a subclass instantiated or ``PANEL``."""
    if isinstance(loaded, type) and issubclass(loaded, Panel):
        return loaded()
    if not isinstance(loaded, Panel):
        return getattr(loaded, "PANEL", loaded)
    return loaded


def _failure(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"


class Registry:
    """The panels of one portal, in navigation order, with every call to a panel isolated."""

    def __init__(self, panels: Iterable[Panel]) -> None:
        """Keep the panels sorted by section, order and title."""
        self.panels = sorted(panels, key=lambda p: (SECTIONS.index(p.section), p.order, p.title.lower(), p.id))
        self._by_id = {p.id: p for p in self.panels}

    @classmethod
    def load(
        cls,
        builtins: Iterable[str] = BUILTINS,
        plugins: Iterable[Any] | None = None,
        enabled: Iterable[str] | None = None,
    ) -> Registry:
        """Load the built-ins and the entry points (``plugins`` stands for them in tests); keep only ``enabled``."""
        found: list[Panel] = []
        taken: set[str] = set()

        def add(name: str, load: Any) -> None:  # noqa: ANN401 - a zero-argument loader
            try:
                panel = _from(load())
            except Exception as error:  # noqa: BLE001 - a panel that fails to load never breaks the portal
                LOG.warning("panel %s failed to load: %s", name, _failure(error))
                found.append(Broken(name, f"failed to load: {_failure(error)}"))
                return
            problem = check(panel)
            if problem is not None or not isinstance(panel, Panel):
                found.append(Broken(name, problem or "not a panel"))
            elif panel.id in taken:
                found.append(Broken(f"{panel.id}-duplicate", f"panel id {panel.id} is already registered ({name})"))
            else:
                taken.add(panel.id)
                found.append(panel)

        for path in builtins:
            add(path.rsplit(".", 1)[-1], lambda path=path: importlib.import_module(path))
        for point in entry_points(group=ENTRY_POINTS) if plugins is None else plugins:
            add(point.name, point.load)
        wanted = None if enabled is None else set(enabled)
        return cls(p for p in found if wanted is None or p.id in wanted)

    def get(self, panel_id: str) -> Panel | None:
        """Return the panel ``panel_id``, or ``None``."""
        return self._by_id.get(panel_id)

    def summary(self, panel: Panel, ctx: PortalContext) -> Summary:
        """Return the panel's summary, or ``unknown`` with the reason it is unavailable or failed."""
        try:
            reason = panel.available(ctx)
            if reason:
                return Summary("unknown", source=panel.source, reason=reason)
            found = panel.summary(ctx)
            if not isinstance(found, Summary):
                return Summary("unknown", source=panel.source, reason="the panel's summary is not a Summary")
        except Unavailable as error:
            return Summary("unknown", source=panel.source, reason=str(error))
        except Exception as error:  # noqa: BLE001 - one panel's failure is its own state, never the portal's
            traceback.print_exc()
            LOG.warning("panel %s summary failed: %s", panel.id, _failure(error))  # the full detail stays in the log
            return Summary(
                "unknown", source=panel.source, reason=f"the summary failed: {short_reason(error, panel.id)}"
            )
        return found

    def inbox(self, ctx: PortalContext) -> list[dict[str, Any]]:
        """Return every available panel's items, heaviest state first; a failing panel contributes nothing."""
        items: list[dict[str, Any]] = []
        for panel in self.panels:
            try:
                if panel.available(ctx):
                    continue
                items.extend(item.payload() for item in panel.inbox(ctx))
            except Exception as error:  # noqa: BLE001 - one panel's failure is its own state, never the portal's
                LOG.warning("panel %s inbox failed: %s", panel.id, _failure(error))
        return sorted(items, key=lambda i: (-weight(i["state"]), i.get("since") or "", i["panel"], i["id"]))

    def panels_payload(self, ctx: PortalContext) -> list[dict[str, Any]]:
        """Return every panel's declaration with its summary."""
        return [{**p.describe(ctx), "summary": self.summary(p, ctx).payload()} for p in self.panels]

    def aggregate(self, ctx: PortalContext) -> dict[str, Any]:
        """Return what the tray reads: the heaviest state, the items waiting in all, and each panel's summary."""
        rows = [{"id": p.id, "title": p.title, **self.summary(p, ctx).payload()} for p in self.panels]
        return {
            "state": heaviest([r["state"] for r in rows]),
            "waiting": sum(r["waiting"] for r in rows),
            "panels": rows,
        }

    def read(self, panel: Panel, name: str, ctx: PortalContext, query: dict[str, str]) -> Any:  # noqa: ANN401
        """Run one named read; raise :class:`KeyError` for an unknown read and :class:`Unavailable` when it cannot."""
        fn = panel.reads().get(name)
        if fn is None:
            raise KeyError(name)
        reason = panel.available(ctx)
        if reason:
            raise Unavailable(reason)
        return fn(ctx, query)

    def write(self, panel: Panel, name: str, ctx: PortalContext, body: Mapping[str, Any]) -> Any:  # noqa: ANN401
        """Run one named write; raise :class:`KeyError` for an unknown write and :class:`Unavailable` when it cannot."""
        action = panel.writes().get(name)
        if action is None:
            raise KeyError(name)
        reason = panel.available(ctx)
        if reason:
            raise Unavailable(reason)
        return action.run(ctx, body)


__all__ = ["BUILTINS", "ENTRY_POINTS", "Broken", "Registry", "Unavailable"]

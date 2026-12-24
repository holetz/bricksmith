"""The ``home`` panel: the portal's first screen, one card per panel and one queue of what waits for a person.

The screen reads the aggregate the shell already serves (``/api/panels`` for the cards, ``/api/inbox`` for the queue
that the tray's ``/api/summary`` counts), so this panel adds no read of its own; it is first in the navigation.
"""

from __future__ import annotations

from pathlib import Path

from bricksmith.portal.panel import Panel, Summary


class Home(Panel):
    """The overview of every other panel."""

    id = "home"
    title = "Home"
    section = "overview"
    of_portal = True
    order = 0
    icon = "home"
    screen = Path(__file__).parent.parent / "static" / "screens" / "home.js"
    source = "every enabled panel's summary and inbox"
    cli = "bricksmith portal panels --project {project}"

    def summary(self, ctx: object) -> Summary:  # noqa: ARG002 - the overview has no state of its own
        """Report ``ok``: the cards carry the other panels' states."""
        return Summary("ok", text="what waits for a person, across every panel", source=self.source)


PANEL = Home()

"""The ``states`` panel: a gallery of every shared state, the one place tests assert they look and read the same.

It has no data. Its screen renders the kit's own components (the five state badges, loading, empty, error, offline,
unavailable), so a change to a state shows here and the browser tests pin it.
"""

from __future__ import annotations

from pathlib import Path

from bricksmith.portal.panel import Panel, Summary


class States(Panel):
    """The states library on one screen."""

    id = "states"
    title = "States"
    section = "support"
    of_portal = True
    order = 30
    icon = "panel"
    screen = Path(__file__).parent.parent / "static" / "screens" / "states.js"
    source = "the portal's shared states library"
    cli = "bricksmith portal panels --project {project}"

    def summary(self, ctx: object) -> Summary:  # noqa: ARG002 - a gallery has no state of its own
        """Report ``ok``."""
        return Summary("ok", text="how every state looks and reads", source=self.source)


PANEL = States()

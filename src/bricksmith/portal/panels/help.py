"""The ``help`` panel: a searchable guide to every screen and the command that answers the same question.

The guide is built from the registry the server uses, so a panel a project adds through the entry point group shows up
with its source and CLI. It reads each panel's declaration only, never its data, so opening Help costs nothing.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.portal.panel import Panel, Summary

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.portal.panel import PortalContext, Read


class Help(Panel):
    """What each screen is for, where its data comes from and the equivalent command."""

    id = "help"
    title = "Help"
    section = "support"
    of_portal = True
    order = 10
    icon = "help"
    screen = Path(__file__).parent.parent / "static" / "screens" / "help.js"
    source = "the declaration of every registered panel"
    cli = "bricksmith portal panels --project {project}"

    def summary(self, ctx: PortalContext) -> Summary:  # noqa: ARG002 - a guide has no state of its own
        """Report ``ok``."""
        return Summary("ok", text="screens, commands and keyboard shortcuts", source=self.source)

    def reads(self) -> Mapping[str, Read]:
        """One read, ``guide``."""
        return {"guide": self.guide}

    @staticmethod
    def guide(ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
        """Return one entry per registered panel: title, section, source, CLI command and link."""
        from bricksmith.portal.registry import Broken, Registry  # noqa: PLC0415 - the registry imports the panels

        entries = [
            {
                "id": p.id,
                "title": p.title,
                "section": p.section,
                "source": p.source,
                "cli": p.cli.format(project=ctx.project),
                "href": f"#/{p.id}",
            }
            for p in Registry.load().panels
            if not isinstance(p, Broken)
        ]
        return {"entries": entries}


PANEL = Help()

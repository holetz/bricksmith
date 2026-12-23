"""The `sobre` panel: which project the portal serves and which quenching runs it.

Ported from bricksmith (`src/bricksmith/portal/panels/about.py`); it proves the shell end to end."""
from __future__ import annotations

import platform

from quenching.common.version import VERSION
from quenching.portal.panel import Panel, PortalContext, Summary


class Sobre(Panel):
    id = "sobre"
    title = "Sobre"
    section = "settings"
    icon = "help"
    order = 900
    screen = True
    source = "o store de specs deste projeto"
    cli = "cq specs config"

    def summary(self, ctx: PortalContext) -> Summary:
        return Summary("ok", text=f"quenching {VERSION} · {ctx.project}", source=self.source)

    def reads(self):
        return {"info": self.info}

    @staticmethod
    def info(ctx: PortalContext, _query) -> dict:
        return {"project": ctx.project, "path": ctx.root, "version": VERSION,
                "backend": getattr(ctx.store, "name", "") or "",
                "readOnly": ctx.read_only, "python": platform.python_version()}


PANEL = Sobre()

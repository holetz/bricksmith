"""The `inicio` panel: the portal's first screen, one card per panel and one queue of what waits for a person.

Ported from bricksmith (`src/bricksmith/portal/panels/home.py`). The screen reads the aggregate the shell already
serves (`/api/shell`: every panel's summary for the cards, and the single `inbox` merged from every mounted panel,
heaviest state first), so this panel adds no read of its own; it is first in the navigation.
"""
from __future__ import annotations

from quenching.portal.panel import Panel, PortalContext, Summary


class Inicio(Panel):
    id = "inicio"
    title = "Início"
    section = "overview"
    order = 0
    icon = "home"
    screen = True
    source = "o resumo e a caixa de entrada de cada painel montado"
    cli = "cq specs rank --json"

    def summary(self, ctx: PortalContext) -> Summary:  # noqa: ARG002 — the overview has no state of its own
        """`ok`: the cards carry the other panels' states."""
        return Summary("ok", text="o que espera uma pessoa, em todos os painéis", source=self.source)


PANEL = Inicio()

"""The ``stability`` panel (engineering): data-load stability, alerts, parameters, marks and runs of every dataset.

The screen reuses the monitoring app's pages over the monitoring API mounted at ``/api/monitoring``
(:mod:`bricksmith.portal.monitoring`); the summary and the inbox read the same operations.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.portal import monitoring
from bricksmith.portal.panel import InboxItem, Panel, Summary

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.portal.panel import PortalContext, Read
    from bricksmith.portal.server import Portal

KIND = "stability"


class Stability(Panel):
    """Stability monitoring of the project's datasets."""

    id = "stability"
    title = "Stability"
    section = "engineering"
    order = 10
    icon = "pulse"
    screen = Path(__file__).parent.parent / "static" / "screens" / "stability.js"
    source = monitoring.SOURCE[KIND]
    cli = "bricksmith app --monitor stability --scope <catalog.schema> --warehouse <id> --profile <profile>"

    def available(self, ctx: PortalContext) -> str | None:
        """Return the missing setting, or ``None``."""
        return monitoring.unavailable(ctx.config, on_behalf_of_ok=ctx.token is not None)

    def summary(self, ctx: PortalContext) -> Summary:
        """Critical when a dataset is red, attention when one is yellow or a proposal waits."""
        return monitoring.status(ctx, KIND, self.id, self.source)

    def renew(self, ctx: PortalContext) -> None:
        """Drop the caller's cached monitoring reads, so what is read next comes from the warehouse."""
        monitoring.renew(ctx, KIND)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        """Critical open alerts and limit proposals awaiting approval."""
        return monitoring.waiting(ctx, KIND, self.id)

    def reads(self) -> Mapping[str, Read]:
        """One read, ``status``: the datasets with their state words."""
        return {"status": lambda ctx, _query: monitoring.read_status(ctx, KIND)}

    def mount(self, portal: Portal) -> tuple[str, Any]:
        """Mount the monitoring API."""
        return monitoring.mount(portal)


PANEL = Stability()

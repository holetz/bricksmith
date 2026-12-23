"""The ``home`` panel: registered, first in the navigation and ``ok``; the queue it shows is the registry's inbox."""

# ruff: noqa: ARG002 - the fakes keep the panel signatures

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from bricksmith.portal.panel import InboxItem, Panel, PortalContext, check
from bricksmith.portal.panels.home import PANEL, Home
from bricksmith.portal.registry import BUILTINS, Registry

if TYPE_CHECKING:
    from pathlib import Path
    from typing import Any


class Alerts(Panel):
    id, title, section, order = "alerts", "Alerts", "data", 10

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        return [
            InboxItem("alerts", "old", "Old", "attention", since="2026-01-01"),
            InboxItem("alerts", "hot", "Hot", "critical"),
        ]


class Runs(Panel):
    id, title, section, order = "runs", "Runs", "engineering", 10

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        return [InboxItem("runs", "new", "New", "attention", since="2026-02-01")]


def _ctx(tmp_path: Path) -> PortalContext:
    return PortalContext(tmp_path, cast("Any", None))


def test_home_keeps_the_panel_contract_and_is_registered_first() -> None:
    assert check(PANEL) is None
    assert BUILTINS[0] == "bricksmith.portal.panels.home"
    assert (PANEL.id, PANEL.section, PANEL.order) == ("home", "overview", 0)
    assert PANEL.screen is not None
    assert PANEL.screen.name == "home.js"


def test_home_is_ok_and_leads_the_navigation(tmp_path: Path) -> None:
    summary = Home().summary(_ctx(tmp_path))
    assert (summary.state, summary.waiting) == ("ok", 0)
    registry = Registry.load(builtins=("bricksmith.portal.panels.home", "bricksmith.portal.panels.about"), plugins=[])
    assert [p.id for p in registry.panels] == ["home", "about"]


def test_the_queue_home_shows_is_sorted_by_severity_then_age(tmp_path: Path) -> None:
    registry = Registry([Home(), Alerts(), Runs()])
    queue = registry.inbox(_ctx(tmp_path))["items"]
    assert [i["id"] for i in queue] == ["hot", "old", "new"]

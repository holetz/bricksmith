"""The ``help`` and ``states`` panels: registered, light and declarative."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.portal.panel import PortalContext, check
from bricksmith.portal.panels.help import PANEL as HELP
from bricksmith.portal.panels.states import PANEL as STATES
from bricksmith.portal.registry import BUILTINS, Registry

if TYPE_CHECKING:
    from pathlib import Path


def _ctx(root: Path) -> PortalContext:
    return PortalContext(root, None)  # type: ignore[arg-type]


def test_both_panels_keep_the_contract_and_are_registered() -> None:
    for panel in (HELP, STATES):
        assert check(panel) is None
        assert (panel.section, panel.screen is not None and panel.screen.name == f"{panel.id}.js") == ("support", True)
        assert f"bricksmith.portal.panels.{panel.id}" in BUILTINS
    assert HELP.order < STATES.order


def test_summaries_are_ok(tmp_path: Path) -> None:
    assert HELP.summary(_ctx(tmp_path)).state == "ok"
    assert STATES.summary(_ctx(tmp_path)).state == "ok"


def test_the_guide_lists_every_panel_with_source_cli_and_link(tmp_path: Path) -> None:
    guide = HELP.guide(_ctx(tmp_path), {})
    by_id = {e["id"]: e for e in guide["entries"]}
    assert {"home", "about", "help", "settings", "states"} <= set(by_id)
    assert by_id["help"]["cli"] == f"bricksmith portal panels --project {tmp_path}"
    assert by_id["settings"]["href"] == "#/settings"
    assert all(e["source"] and e["title"] and e["section"] for e in guide["entries"])
    assert [e["id"] for e in guide["entries"]] == [p.id for p in Registry.load().panels if p.id in by_id]

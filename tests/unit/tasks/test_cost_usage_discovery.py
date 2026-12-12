from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING, Any

from bricksmith.tasks.cost_usage import KEYS, OPTION_KEY
from bricksmith.tasks.discovery import discover
from bricksmith.tasks.project import load_project

if TYPE_CHECKING:
    from pathlib import Path


def test_static_discovery_finds_a_cost_usage_table(tmp_path: Path) -> None:
    path = tmp_path / "catalogs" / "main" / "ops" / "costs.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        textwrap.dedent("""
            from bricksmith.tasks import CostUsageTable

            class ProjectCosts(CostUsageTable):
                cost_usage = "usage_daily"
                cost_days = 35
                cost_tag_keys = ("project", "cost_center")
        """),
        encoding="utf-8",
    )
    discovery = discover(load_project(tmp_path))
    assert discovery.diagnostics == ()
    [definition] = discovery.definitions
    assert definition.declaration.kind == "cost_usage_table"
    assert definition.declaration.options["keys"] == list(KEYS["usage_daily"])
    option: dict[str, Any] = dict(definition.declaration.options[OPTION_KEY])  # type: ignore[call-overload]
    assert option["tag_keys"] == ["project", "cost_center"]

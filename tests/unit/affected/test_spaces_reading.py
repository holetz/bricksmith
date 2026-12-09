"""A changed source table names the declared Genie agents that read it, so they are re-benchmarked."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.affected import spaces_reading

if TYPE_CHECKING:
    from pathlib import Path

SPACES = """
    from bricksmith.dab.genie import GenieSpaceSpec, TableSource

    SHOP = GenieSpaceSpec("shop", "Shop", "w", sources=(TableSource(task="main.shop.summary"),))
    SIDE = GenieSpaceSpec("side", "Side", "w", sources=(TableSource(identifier="ext.side.`orders`"),))
"""


@pytest.fixture
def spaces_reading_project(tmp_path: Path) -> Path:
    (tmp_path / "bricksmith.toml").write_text('[bundle]\ngenie_spaces = ["spaces/agents.py"]\n', encoding="utf-8")
    (tmp_path / "spaces").mkdir()
    (tmp_path / "spaces" / "agents.py").write_text(textwrap.dedent(SPACES), encoding="utf-8")
    return tmp_path


def test_a_changed_task_table_names_the_agent_reading_it(spaces_reading_project: Path) -> None:
    assert spaces_reading(spaces_reading_project, ["main.shop.summary"]) == ("shop",)


def test_a_physical_name_reaches_the_agent_by_its_last_part(spaces_reading_project: Path) -> None:
    assert spaces_reading(spaces_reading_project, ["dev_main.shop.summary", "ext.side.orders"]) == ("shop", "side")
    assert spaces_reading(spaces_reading_project, ["`ext`.`side`.`Orders`"]) == ("side",)


def test_an_unread_table_names_no_agent(spaces_reading_project: Path) -> None:
    assert spaces_reading(spaces_reading_project, ["main.shop.raw", " "]) == ()
    assert spaces_reading(spaces_reading_project, []) == ()

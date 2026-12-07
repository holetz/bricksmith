"""Declared folders for immutable-identity resources, on synthetic projects."""

from __future__ import annotations

import textwrap
import tomllib
from typing import TYPE_CHECKING

import pytest

from bricksmith.dab import build_resources, paths
from bricksmith.dab.spec import parse_settings
from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.dab.build import Assembly

ORDERS = 'from bricksmith.tasks import Task\nclass Orders(Task):\n    outputs = "orders"\n    def run(self, ctx): ...\n'


def spaces_file(parent_path: str) -> str:
    line = f'        parent_path="{parent_path}",\n' if parent_path else ""
    return (
        "from bricksmith.dab.genie import GenieSpaceSpec, TableSource\n"
        "SALES = GenieSpaceSpec(\n"
        '    key="sales", title="Sales", warehouse_id="w1",\n'
        f"{line}"
        '    sources=(TableSource(task="main.sales.orders"),),\n)\n'
    )


UNITS = """
[units.{name}]
root = "{root}"
select = ["main.sales.*"]
[units.{name}.owns]
"genie_spaces.sales" = "the space is read by the sales unit"
"""

BASE = '[bundle]\ngenie_spaces = ["spaces.py"]\n'


def project(root: Path, toml: str, parent_path: str = "") -> Path:
    task = root / "catalogs/main/sales/orders.py"
    task.parent.mkdir(parents=True, exist_ok=True)
    task.write_text(ORDERS, encoding="utf-8")
    (root / "spaces.py").write_text(spaces_file(parent_path), encoding="utf-8")
    (root / "bricksmith.toml").write_text(textwrap.dedent(toml), encoding="utf-8")
    return root


def codes(assembly: Assembly) -> set[str]:
    return {item.code for item in assembly.errors}


def test_a_declared_folder_becomes_the_spaces_parent_path(tmp_path: Path) -> None:
    root = project(tmp_path, BASE + '[paths]\n"genie_spaces.sales" = "/Workspace/Shared/genie"\n')
    assembly = build_resources(root)
    assert assembly.ok, assembly.errors
    assert assembly.resources.genie_spaces[0].parent_path == "/Workspace/Shared/genie"


def test_a_project_without_paths_renders_as_before(tmp_path: Path) -> None:
    assembly = build_resources(project(tmp_path, BASE, "/Workspace/Shared/own"))
    assert assembly.ok, assembly.errors
    assert assembly.resources.genie_spaces[0].parent_path == "/Workspace/Shared/own"


def test_two_different_folders_conflict(tmp_path: Path) -> None:
    root = project(tmp_path, BASE + '[paths]\n"genie_spaces.sales" = "/a"\n', "/b")
    assert codes(build_resources(root)) == {"path_conflict"}


def test_the_same_folder_twice_is_not_a_conflict(tmp_path: Path) -> None:
    root = project(tmp_path, BASE + '[paths]\n"genie_spaces.sales" = "/a"\n', "/a")
    assert build_resources(root).ok


def test_a_path_for_an_undeclared_space_is_an_error(tmp_path: Path) -> None:
    root = project(tmp_path, BASE + '[paths]\n"genie_spaces.ghost" = "/a"\n')
    assert codes(build_resources(root)) == {"unknown_path"}


def test_a_dashboard_path_needs_no_space(tmp_path: Path) -> None:
    root = project(tmp_path, BASE + '[paths]\n"dashboards.usage" = "/Workspace/Shared/dash"\n')
    assert build_resources(root).ok
    assert paths.folder(root, "dashboards.usage") == "/Workspace/Shared/dash"
    assert paths.folder(root, "dashboards.other") == ""


def test_with_units_a_folder_that_follows_the_bundle_is_unstable(tmp_path: Path) -> None:
    follows = "${workspace.file_path}/genie"
    toml = BASE + UNITS.format(name="serve", root="units/serve")
    assembly = build_resources(project(tmp_path, toml, follows))
    assert codes(assembly) == {"unstable_path"}
    declared = toml + '[paths]\n"genie_spaces.sales" = "/Workspace/Shared/genie"\n'
    assert build_resources(project(tmp_path, declared)).ok


def test_without_units_a_bundle_relative_folder_stays_allowed(tmp_path: Path) -> None:
    assert build_resources(project(tmp_path, BASE, "${workspace.file_path}/genie")).ok


def test_renaming_a_unit_moves_no_folder(tmp_path: Path) -> None:
    paths_toml = '[paths]\n"genie_spaces.sales" = "/Workspace/Shared/genie"\n'
    before = project(tmp_path / "a", BASE + UNITS.format(name="serve", root="units/serve") + paths_toml)
    after = project(tmp_path / "b", BASE + UNITS.format(name="reports", root="units/reports") + paths_toml)
    (old,) = build_resources(before, unit="serve").resources.genie_spaces
    (new,) = build_resources(after, unit="reports").resources.genie_spaces
    assert old == new
    assert old.parent_path == "/Workspace/Shared/genie"


@pytest.mark.parametrize(
    ("toml", "message"),
    [
        ('[paths]\n"jobs.x" = "/a"\n', "genie_spaces.<key>"),
        ('[paths]\n"genie_spaces.x" = "relative"\n', "absolute"),
        ('[paths]\n"genie_spaces.x" = "/${bundle.name}/x"\n', "literal"),
        ('[paths]\n"genie_spaces.x" = "/${workspace.root_path}"\n', "literal"),
        ('[adopt]\n"dashboards.x" = "id"\n', "genie_spaces.<key>"),
        ('[adopt]\n"genie_spaces.x" = " "\n', "remote id"),
    ],
)
def test_a_malformed_declaration_is_a_config_error(toml: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_settings(tomllib.loads(toml))

"""What a change does not travel through: a second by-name list, a type-only import and a web asset's whole package."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.affected.changes import Change, ChangeSet
from bricksmith.affected.imports import build_import_graph
from bricksmith.affected.select import AffectedSettings, select_from

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

#: A panel a registry loads by name, a command line that the group list names, and the server of the static files.
PROJECT = {
    "src/app/__init__.py": "",
    "src/app/panel.py": "",
    "src/app/registry.py": "BUILTINS = ('app.panel',)\n",
    "src/app/cli.py": "def run():\n    from app import registry\n",
    "src/app/server.py": "from app import registry\nfrom fastapi.staticfiles import StaticFiles\nStaticFiles(d=1)\n",
    "src/app/static/screen.js": "",
    "src/app/query.sql": "",
    "src/app/typed.py": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from app import panel\n",
    "src/main/groups.py": "GROUPS = ('app.cli',)\n",
    "src/main/uses.py": "import app\n",
    "tests/test_main.py": "from main import groups\n",
    "tests/test_cli.py": "from app import cli\n",
    "tests/test_server.py": "from app import server\n",
    "tests/test_uses.py": "from main import uses\n",
    "tests/test_walks.py": "FOLDER = 'static'\n",
    "tests/test_named.py": "import importlib\nimportlib.import_module('app.cli')\n",
}


def _selected(root: Path, path: str) -> set[str]:
    for name, text in PROJECT.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    changes = ChangeSet(base="b", merge_base="b", changes=(Change(path, "M"),))
    report = select_from(root, changes, sorted(PROJECT), AffectedSettings())
    assert not report.everything, report.reasons
    return {name.removeprefix("tests/test_").removesuffix(".py") for name in report.tests}


def test_a_change_follows_one_quoted_name_list_and_not_a_second(tmp_path: Path) -> None:
    assert _selected(tmp_path, "src/app/panel.py") == {"cli", "server", "named"}


def test_a_direct_change_still_reaches_the_group_list(tmp_path: Path) -> None:
    assert "main" in _selected(tmp_path, "src/app/cli.py")


def test_a_type_only_import_is_not_an_edge(tmp_path: Path) -> None:
    _selected(tmp_path, "src/app/panel.py")
    graph = build_import_graph(tmp_path, sorted(PROJECT), ("src", "."))
    assert "src/app/panel.py" not in graph.imports["src/app/typed.py"]


def test_a_web_asset_selects_who_serves_it_and_who_walks_the_folder(tmp_path: Path) -> None:
    assert _selected(tmp_path, "src/app/static/screen.js") == {"server", "walks"}


def test_a_data_file_that_is_not_a_web_asset_is_a_change_of_its_package(tmp_path: Path) -> None:
    assert _selected(tmp_path, "src/app/query.sql") == {"cli", "server", "named", "main", "uses"}


def test_a_static_file_nothing_mounts_is_a_change_of_its_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(PROJECT, "src/app/server.py", "from app import registry\n")
    assert "main" in _selected(tmp_path, "src/app/static/screen.js")

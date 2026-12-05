"""The loader imports absolute project modules that discovery resolves from the project root."""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import sys
import textwrap
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from bricksmith.graph import load_graph
from bricksmith.runner import loader
from bricksmith.runner.loader import load_task_class

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path
    from types import ModuleType


def project(root: Path, files: dict[str, str]) -> Path:
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    return root


SHARED = """
    from bricksmith.tasks import Task

    class Audited(Task):
        abstract = True
        protected = PROTECTED
"""
ORDERS = """
    from lib.shared import Audited

    class Orders(Audited):
        def run(self, ctx):
            from lib.helpers import rows

            ctx.write("orders", rows())
"""


def files(*, protected: bool) -> dict[str, str]:
    return {
        "lib/shared.py": SHARED.replace("PROTECTED", repr(protected)),
        "lib/helpers.py": "def rows():\n    return [1]\n",
        "catalogs/main/s/orders.py": ORDERS,
    }


def test_an_absolute_project_import_loads_as_discovery_resolves_it(tmp_path: Path) -> None:
    root = project(tmp_path, files(protected=True))
    graph = load_graph(root)
    assert graph.ok
    node = graph.task("main.s.orders")
    cls = load_task_class(root, node.path, node.cls)
    assert cls.declaration.protected
    writes: list[tuple[str, object]] = []
    cls().run(SimpleNamespace(write=lambda name, data: writes.append((name, data))))  # type: ignore[arg-type]
    assert writes == [("orders", [1])]
    assert sys.modules["lib.shared"].__file__ == str(root.resolve() / "lib/shared.py")
    other = project(tmp_path / "other", files(protected=False))
    assert not load_task_class(other, node.path, node.cls).declaration.protected


@pytest.mark.parametrize("marker", [None, "lib/__init__.py"], ids=["namespace", "regular"])
def test_an_installed_namespace_folder_never_hides_a_project_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marker: str | None
) -> None:
    elsewhere = project(tmp_path / "installed", {"lib/vendored.py": "VALUE = 2\n"})
    monkeypatch.syspath_prepend(str(elsewhere))
    extra = {marker: ""} if marker else {}
    root = project(tmp_path / "project", {**files(protected=True), **extra})
    node = load_graph(root).task("main.s.orders")
    assert load_task_class(root, node.path, node.cls).declaration.protected
    assert sys.modules["lib.shared"].__file__ == str(root.resolve() / "lib/shared.py")
    if marker is None:  # two namespace folders keep both importable
        assert importlib.import_module("lib.vendored").VALUE == 2


def test_a_project_folder_never_shadows_an_installed_module(tmp_path: Path) -> None:
    root = project(
        tmp_path,
        {
            "json/__init__.py": "raise RuntimeError('shadowed')\n",
            "catalogs/main/s/a.py": "import json\nfrom bricksmith.tasks import Task\n\nclass A(Task):\n    pass\n",
        },
    )
    assert load_task_class(root, "catalogs/main/s/a.py", "A").declaration.name == "a"


def test_the_loader_installs_without_the_stock_path_finder_on_the_meta_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Wrapped(importlib.abc.MetaPathFinder):
        """An embedder's finder that answers like ``PathFinder`` without being it."""

        def find_spec(
            self,
            fullname: str,
            path: Sequence[str] | None,
            target: ModuleType | None = None,  # noqa: ARG002
        ) -> importlib.machinery.ModuleSpec | None:
            return importlib.machinery.PathFinder.find_spec(fullname, path)

    ours = (importlib.machinery.PathFinder, loader._FINDER, loader._NAMESPACES)  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(sys, "meta_path", [finder for finder in sys.meta_path if finder not in ours])
    sys.meta_path.append(Wrapped())
    root = project(tmp_path, files(protected=True))
    node = load_graph(root).task("main.s.orders")
    assert load_task_class(root, node.path, node.cls).declaration.protected

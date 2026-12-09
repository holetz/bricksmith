"""A package ``__init__.py`` whose re-exports sit under ``if TYPE_CHECKING:`` is lazy for the affected selector.

Importing a submodule then no longer reaches its siblings through the package, while importing a re-exported name,
the package itself or the package from its parent still reaches the module that defines the name.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.affected import build_import_graph

if TYPE_CHECKING:
    from pathlib import Path

LAZY_INIT = """from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pkg.alpha import ALPHA
    from .beta import BETA

__all__ = ["ALPHA", "BETA"]
"""

FILES = {
    "src/pkg/__init__.py": LAZY_INIT,
    "src/pkg/alpha.py": "ALPHA = 1\n",
    "src/pkg/beta.py": "BETA = 2\n",
    "src/pkg/gamma.py": "GAMMA = 3\n",
    "tests/test_gamma.py": "from pkg.gamma import GAMMA\n",
    "tests/test_name.py": "from pkg import ALPHA\n",
    "tests/test_relative_name.py": "from pkg import BETA\n",
    "tests/test_package.py": "import pkg\n",
    "tests/test_from_parent.py": "from src import pkg\n",
    "tests/test_star.py": "from pkg import *\n",
    "tests/test_submodule.py": "from pkg import gamma\n",
}


def graph(tmp_path: Path):  # noqa: ANN201 - the graph under test
    for relative, text in FILES.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return build_import_graph(tmp_path, list(FILES), ("src", "."))


def test_a_lazy_init_does_not_import_its_reexports(tmp_path: Path) -> None:
    built = graph(tmp_path)
    assert "src/pkg/alpha.py" not in built.imports["src/pkg/__init__.py"]
    assert "src/pkg/beta.py" not in built.imports["src/pkg/__init__.py"]


def test_a_sibling_change_does_not_reach_through_a_lazy_init(tmp_path: Path) -> None:
    built = graph(tmp_path)
    assert "tests/test_gamma.py" not in built.importers(["src/pkg/alpha.py"])
    assert "tests/test_submodule.py" not in built.importers(["src/pkg/alpha.py"])


def test_a_reexported_name_reaches_its_defining_module(tmp_path: Path) -> None:
    built = graph(tmp_path)
    assert "src/pkg/alpha.py" in built.imports["tests/test_name.py"]
    assert "src/pkg/beta.py" not in built.imports["tests/test_name.py"]
    assert "src/pkg/beta.py" in built.imports["tests/test_relative_name.py"]


def test_the_package_itself_reaches_every_reexport(tmp_path: Path) -> None:
    built = graph(tmp_path)
    for test in ("tests/test_package.py", "tests/test_from_parent.py", "tests/test_star.py"):
        assert {"src/pkg/alpha.py", "src/pkg/beta.py"} <= built.imports[test], test
    assert "tests/test_gamma.py" in built.importers(["src/pkg/__init__.py"])

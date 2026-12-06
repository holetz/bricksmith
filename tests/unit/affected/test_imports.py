"""The static import graph resolves absolute, relative, lazy and string imports to files, packages included."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.affected import build_import_graph
from bricksmith.affected.imports import string_literals

if TYPE_CHECKING:
    from pathlib import Path

FILES = {
    "src/pkg/__init__.py": "",
    "src/pkg/core.py": "VALUE = 1\n",
    "src/pkg/sub/__init__.py": "",
    "src/pkg/sub/leaf.py": "from .. import core\n",
    "src/pkg/sub/sibling.py": "from .leaf import *\n",
    "src/pkg/lazy.py": "def load():\n    import pkg.core\n    return pkg.core\n",
    "src/pkg/plugins.py": 'PLUGINS = ("pkg.sub.leaf",)\n',
    "src/pkg/broken.py": "def (:\n",
    "tests/test_core.py": "from pkg.core import VALUE\n",
    "tests/test_lazy.py": "from pkg import lazy\n",
    "tools/odd-name.py": "import pkg.sub\n",
}


def graph(tmp_path: Path):  # noqa: ANN201 - the graph under test
    for relative, text in FILES.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return build_import_graph(tmp_path, [*FILES, "README.md"], ("src", "."))


def test_files_get_a_module_name_per_root(tmp_path: Path) -> None:
    built = graph(tmp_path)
    assert built.names["src/pkg/core.py"] == ("pkg.core", "src.pkg.core")
    assert built.names["src/pkg/__init__.py"] == ("pkg", "src.pkg")
    assert built.names["tools/odd-name.py"] == ()
    assert "README.md" not in built.paths


def test_each_import_form_becomes_an_edge(tmp_path: Path) -> None:
    built = graph(tmp_path)
    assert "src/pkg/core.py" in built.imports["src/pkg/sub/leaf.py"]
    assert "src/pkg/sub/leaf.py" in built.imports["src/pkg/sub/sibling.py"]
    assert "src/pkg/core.py" in built.imports["src/pkg/lazy.py"]
    assert "src/pkg/sub/leaf.py" in built.imports["src/pkg/plugins.py"]
    assert "src/pkg/core.py" in built.imports["tests/test_core.py"]
    assert built.imports["src/pkg/broken.py"] == frozenset()


def test_importing_a_module_depends_on_its_packages(tmp_path: Path) -> None:
    built = graph(tmp_path)
    assert {"src/pkg/__init__.py", "src/pkg/sub/__init__.py"} <= built.imports["tools/odd-name.py"]
    assert "tests/test_core.py" in built.importers(["src/pkg/__init__.py"])


def test_importers_is_the_transitive_reverse_closure(tmp_path: Path) -> None:
    built = graph(tmp_path)
    assert built.importers(["src/pkg/core.py"]) == {
        "src/pkg/core.py",
        "src/pkg/sub/leaf.py",
        "src/pkg/sub/sibling.py",
        "src/pkg/lazy.py",
        "src/pkg/plugins.py",
        "tests/test_core.py",
        "tests/test_lazy.py",
    }
    assert built.importers(["not/a/file.py"]) == frozenset()


def test_string_literals_reads_one_line_quoted_strings() -> None:
    assert string_literals("a = 'x.y'\nb = \"docs\"\nc = 'multi\nline'\n") == {"x.y", "docs"}

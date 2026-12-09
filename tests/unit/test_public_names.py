"""Every package keeps its public names, and importing a package loads none of the submodules it re-exports.

``public_names.json`` freezes, per package, each name of ``__all__`` and the module that defines it. A package
``__init__.py`` declares exactly those re-exports (under ``if TYPE_CHECKING:`` when they are lazy) and resolves each
one to the same object as its defining module, so the import graph the affected selector reads and the runtime agree.
"""

from __future__ import annotations

import ast
import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

SNAPSHOT = json.loads((Path(__file__).with_name("public_names.json")).read_text(encoding="utf-8"))
PACKAGES: dict[str, dict[str, str]] = SNAPSHOT["packages"]
EAGER: dict[str, list[str]] = SNAPSHOT["eager"]
SRC = Path(__file__).resolve().parents[2] / "src"
_IGNORED = frozenset({"__future__", "typing", "bricksmith._lazy"})


def _init(package: str) -> Path:
    return SRC.joinpath(*package.split("."), "__init__.py")


def _declared(package: str) -> dict[str, str]:
    found: dict[str, str] = {}

    def walk(body: list[ast.stmt]) -> None:
        for node in body:
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0 and node.module not in _IGNORED:
                found.update({alias.asname or alias.name: node.module for alias in node.names})
            elif isinstance(node, ast.If):
                walk(node.body)

    walk(ast.parse(_init(package).read_text(encoding="utf-8")).body)
    return found


@pytest.mark.parametrize("package", sorted(PACKAGES))
def test_all_is_unchanged(package: str) -> None:
    assert sorted(importlib.import_module(package).__all__) == sorted(PACKAGES[package])


@pytest.mark.parametrize("package", sorted(PACKAGES))
def test_every_public_name_is_its_defining_object(package: str) -> None:
    module = importlib.import_module(package)
    for name, defining in PACKAGES[package].items():
        assert getattr(module, name) is getattr(importlib.import_module(defining), name), f"{package}.{name}"
        assert name in dir(module)


@pytest.mark.parametrize("package", sorted(PACKAGES))
def test_init_declares_the_snapshot(package: str) -> None:
    assert _declared(package) == PACKAGES[package]


_PROBE = """
import importlib, json, sys
before = set(sys.modules)
for name in sys.argv[1:]:
    importlib.import_module(name)
print(json.dumps(sorted(name for name in set(sys.modules) - before if name.startswith("bricksmith."))))
"""


def _loaded(*modules: str) -> set[str]:
    result = subprocess.run([sys.executable, "-c", _PROBE, *modules], check=True, capture_output=True, text=True)
    return set(json.loads(result.stdout))


_SUBMODULES_FIRST = """
import importlib, json, sys
packages = json.loads(sys.argv[1])
for modules in packages.values():
    for module in modules.values():
        importlib.import_module(module)
wrong = [
    f"{package}.{name}"
    for package, modules in packages.items()
    for name, module in modules.items()
    if getattr(importlib.import_module(package), name) is not getattr(importlib.import_module(module), name)
]
print(json.dumps(wrong))
"""


def test_public_names_survive_importing_their_submodules_first() -> None:
    result = subprocess.run(
        [sys.executable, "-c", _SUBMODULES_FIRST, json.dumps(PACKAGES)], check=True, capture_output=True, text=True
    )
    assert json.loads(result.stdout) == []


@pytest.mark.parametrize("package", sorted(PACKAGES))
def test_importing_a_package_loads_no_lazy_export(package: str) -> None:
    eager = {PACKAGES[package][name] for name in EAGER.get(package, ())}
    allowed = _loaded(*eager) if eager else set()
    lazy = {module for name, module in PACKAGES[package].items() if name not in EAGER.get(package, ())}
    assert sorted((_loaded(package) & lazy) - allowed) == []

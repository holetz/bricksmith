"""A static reading of pytest fixtures, so a reached ``conftest.py`` selects the tests it can affect, not everything.

Files are read with :mod:`ast` (nothing is imported). A fixture-hosting file declares fixture names (functions
decorated with ``fixture`` or ``pytest.fixture``, bare or called, ``name=`` honoured); a fixture imported into another
file keeps the name it was declared with, so the declaring file is the one read. A file is *undecidable* when its
fixtures cannot be read this way: an ``autouse`` fixture (it runs for every test), a computed ``name=``, a nested
``pytest_plugins``, an ``import *`` or a source that does not parse. A module-level ``pytest_*`` function is a hook,
and some hooks are not scoped to a directory. Every doubt resolves towards running more tests.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

_FIXTURE = "fixture"
_HOOK_PREFIX = "pytest_"
_PLUGINS = "pytest_plugins"
_OWN_PLUGINS = "it declares its own pytest_plugins"
#: ``request.getfixturevalue(<not a literal>)``: the fixture it asks for cannot be read, so the file matches any name.
_DYNAMIC = re.compile(r"""getfixturevalue\(\s*(?!["'])""")


@dataclass(frozen=True)
class FixtureHost:
    """The fixture names a file declares, whether it defines a hook, and why it is undecidable (or ``""``)."""

    names: frozenset[str] = frozenset()
    hooks: bool = False
    undecidable: str = ""


def parse(source: str) -> ast.Module | None:
    """Return the module tree of ``source``, or ``None`` when it does not parse."""
    try:
        return ast.parse(source)
    except (SyntaxError, ValueError):
        return None


def _literal_names(value: ast.expr) -> tuple[str, ...] | None:
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return (value.value,)
    if isinstance(value, (ast.List, ast.Tuple)):
        names = [item.value for item in value.elts if isinstance(item, ast.Constant) and isinstance(item.value, str)]
        return tuple(names) if len(names) == len(value.elts) else None
    return None


def _plugin_value(node: ast.stmt) -> ast.expr | None:
    """Return the value ``node`` assigns to ``pytest_plugins``, or ``None`` when it assigns something else."""
    if isinstance(node, ast.Assign):
        named = any(isinstance(target, ast.Name) and target.id == _PLUGINS for target in node.targets)
        return node.value if named else None
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == _PLUGINS:
        return node.value
    return None


def _plugin_values(tree: ast.Module) -> list[ast.expr]:
    return [value for node in tree.body if (value := _plugin_value(node)) is not None]


def plugin_names(tree: ast.Module | None) -> tuple[str, ...] | None:
    """Return the module names of a module-level ``pytest_plugins``; ``None`` when they are not literal strings."""
    if tree is None:
        return None
    found: list[str] = []
    for value in _plugin_values(tree):
        names = _literal_names(value)
        if names is None:
            return None
        found += names
    return tuple(found)


def _is_fixture(expression: ast.expr) -> bool:
    if isinstance(expression, ast.Call):
        expression = expression.func
    return (isinstance(expression, ast.Name) and expression.id == _FIXTURE) or (
        isinstance(expression, ast.Attribute) and expression.attr == _FIXTURE
    )


def _fixture_name(function: ast.FunctionDef | ast.AsyncFunctionDef, decorator: ast.expr) -> tuple[str, str]:
    """Return ``(name, why undecidable)`` for one fixture decorator."""
    if not isinstance(decorator, ast.Call):
        return function.name, ""
    name = function.name
    for keyword in decorator.keywords:
        if keyword.arg is None:
            return name, f"fixture {function.name} takes computed arguments"
        if keyword.arg == "autouse" and not (isinstance(keyword.value, ast.Constant) and keyword.value.value is False):
            return name, f"fixture {function.name} is autouse"
        if keyword.arg == "name":
            if not (isinstance(keyword.value, ast.Constant) and isinstance(keyword.value.value, str)):
                return name, f"fixture {function.name} has a computed name"
            name = keyword.value.value
    return name, ""


def read_host(source: str) -> FixtureHost:
    """Read the fixtures a file declares, its hooks and whether it can be read statically."""
    tree = parse(source)
    if tree is None:
        return FixtureHost(undecidable="the file does not parse")
    names: set[str] = set()
    hooks = False
    own = _OWN_PLUGINS if _plugin_values(tree) else ""
    undecidable = ""
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            if any(alias.name == "*" for alias in node.names):
                undecidable = undecidable or "it imports * (its fixture names are unknown)"
            continue
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name.startswith(_HOOK_PREFIX):
            hooks = True
        for decorator in node.decorator_list:
            if _is_fixture(decorator):
                name, why = _fixture_name(node, decorator)
                names.add(name)
                undecidable = undecidable or why
    return FixtureHost(names=frozenset(names), hooks=hooks, undecidable=undecidable or own)


def _words(names: Iterable[str]) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + "|".join(re.escape(name) for name in sorted(names)) + r")\b")


@dataclass(frozen=True)
class FixtureUsers:
    """The test files that may use a changed fixture, and the folders whose every test may.

    ``folders`` holds the directory of each undecidable host (an ``autouse`` fixture, a computed name, ...) whose
    fixtures depend on a known one: an autouse fixture runs for every test under its directory without being named.
    """

    tests: frozenset[str] = frozenset()
    folders: frozenset[str] = frozenset()


def fixture_users(names: Iterable[str], hosts: Mapping[str, str], tests: Mapping[str, str]) -> FixtureUsers:
    """Return the test files (keys of ``tests``, path -> text) that may use a fixture in ``names``.

    The names grow to a fixed point first: a fixture-hosting file of ``hosts`` (path -> text) that mentions a known
    name, or asks for a fixture by a computed name, adds the names it declares, since its fixtures may depend
    on a known one; when that host is undecidable its whole directory is selected too, even when it adds no new
    name (an ``autouse`` override of a known fixture still runs for every test there). A file that is only
    unreadable because it names ``pytest_plugins`` and declares no fixture adds nothing: its plugins are hosts of
    their own. A test matches when its text holds a known name as a word or asks for a computed fixture.
    """
    known = set(names)
    if not known:
        return FixtureUsers()
    readings = {path: read_host(text) for path, text in hosts.items()}
    folders: set[str] = set()
    grown = True
    while grown:
        grown = False
        pattern = _words(known)
        for path, text in hosts.items():
            reading = readings[path]
            if not (pattern.search(text) or _DYNAMIC.search(text)):
                continue
            if reading.undecidable and (reading.names or reading.undecidable != _OWN_PLUGINS):
                folders.add(PurePosixPath(path).parent.as_posix())
            extra = reading.names - known
            if extra:
                known |= extra
                grown = True
    pattern = _words(known)
    users = frozenset(path for path, text in tests.items() if pattern.search(text) or _DYNAMIC.search(text))
    return FixtureUsers(tests=users, folders=frozenset(folders))


__all__ = ["FixtureHost", "FixtureUsers", "fixture_users", "parse", "plugin_names", "read_host"]

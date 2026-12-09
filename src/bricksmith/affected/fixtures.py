"""A static reading of pytest fixtures, so a reached ``conftest.py`` selects the tests it can affect, not everything.

Files are read with :mod:`ast` (nothing is imported). A fixture-hosting file declares fixture names (functions
decorated with ``fixture`` or ``pytest.fixture``, bare or called, ``name=`` honoured); a fixture imported into another
file keeps the name it was declared with, so the declaring file is the one read. A file is *undecidable* when its
fixtures cannot be read this way: an ``autouse`` fixture (it runs for every test), a computed ``name=``, a nested
``pytest_plugins``, an ``import *`` or a source that does not parse. A module-level ``pytest_*`` function is a hook,
and some hooks are not scoped to a directory: :func:`hook_reach` tells whether a hook uses a changed module and how far
it can act. Every doubt resolves towards running more tests.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator, Mapping

_FIXTURE = "fixture"
_HOOK_PREFIX = "pytest_"
_PLUGINS = "pytest_plugins"
_OWN_PLUGINS = "it declares its own pytest_plugins"
#: ``request.getfixturevalue(<not a literal>)``: the fixture it asks for cannot be read, so the file matches any name.
_DYNAMIC = re.compile(r"""getfixturevalue\(\s*(?!["'])""")


#: What the ``pytest_*`` hooks of a file do with the changed modules: ``NONE`` touch none, ``SCOPED`` only act on tests
#: under the file's own directory, ``GLOBAL`` may act on any test.
HOOKS_NONE: Final = "none"
HOOKS_SCOPED: Final = "scoped"
HOOKS_GLOBAL: Final = "global"
#: Names that reach a module without a visible import: a hook using one may touch any module.
_DYNAMIC_NAMES = frozenset({"__import__", "importlib", "import_module", "globals", "vars", "eval", "exec"})
_COLLECTION_HOOK = "pytest_collection_modifyitems"


@dataclass(frozen=True)
class FixtureHost:
    """The fixture names a file declares and why it is undecidable (or ``""``)."""

    names: frozenset[str] = frozenset()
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
    """Read the fixtures a file declares and whether they can be read statically."""
    tree = parse(source)
    if tree is None:
        return FixtureHost(undecidable="the file does not parse")
    names: set[str] = set()
    own = _OWN_PLUGINS if _plugin_values(tree) else ""
    undecidable = ""
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            if any(alias.name == "*" for alias in node.names):
                undecidable = undecidable or "it imports * (its fixture names are unknown)"
            continue
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if _is_fixture(decorator):
                name, why = _fixture_name(node, decorator)
                names.add(name)
                undecidable = undecidable or why
    return FixtureHost(names=frozenset(names), undecidable=undecidable or own)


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


def _loads(node: ast.AST) -> set[str]:
    return {item.id for item in ast.walk(node) if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Load)}


def _stores(node: ast.AST) -> set[str]:
    names = {item.id for item in ast.walk(node) if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store)}
    return names | {
        item.name for item in ast.walk(node) if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def _tainted_imports(node: ast.AST, affected: Collection[str], known: Collection[str]) -> set[str] | None:
    """Return the names the imports under ``node`` bind from an affected module; ``None`` for ``import *`` of one."""
    bound: set[str] = set()
    for item in ast.walk(node):
        if isinstance(item, ast.Import):
            bound |= {(alias.asname or alias.name.split(".")[0]) for alias in item.names if alias.name in affected}
        elif isinstance(item, ast.ImportFrom):
            module = item.module or ""
            for alias in item.names:
                if alias.name == "*":
                    if item.level or module in affected:
                        return None
                    continue
                full = f"{module}.{alias.name}"
                if item.level or full in affected or (module in affected and full not in known):
                    bound.add(alias.asname or alias.name)
    return bound


def _module_taint(tree: ast.Module, affected: Collection[str], known: Collection[str]) -> set[str] | None:
    """Return the module-level names bound from an affected module, directly or by what is derived from them."""
    statements = [node for node in tree.body if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    taint: set[str] = set()
    for node in statements:
        found = _tainted_imports(node, affected, known)
        if found is None:
            return None
        taint |= found
    pending = [*tree.body]
    grown = True
    while grown:
        grown = False
        for node in pending:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            stored = _stores(node)
            if not stored <= taint and _loads(node) & taint:
                taint |= stored
                grown = True
    return taint


def _hooks(tree: ast.Module) -> Iterator[ast.FunctionDef | ast.AsyncFunctionDef]:
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(_HOOK_PREFIX):
            yield node


def _path_of_file(value: ast.expr) -> bool:
    """Tell whether ``value`` is ``Path(__file__)``, optionally followed by ``.resolve()`` or ``.absolute()``."""
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute):
        return value.func.attr in {"resolve", "absolute"} and not value.args and _path_of_file(value.func.value)
    return (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Name)
        and value.func.id == "Path"
        and len(value.args) == 1
        and not value.keywords
        and isinstance(value.args[0], ast.Name)
        and value.args[0].id == "__file__"
    )


def _here(value: ast.expr) -> bool:
    """Tell whether ``value`` is exactly the directory the file lives in: ``Path(__file__).parent``."""
    return isinstance(value, ast.Attribute) and value.attr == "parent" and _path_of_file(value.value)


_ITEM_ATTRIBUTES = frozenset({"add_marker", "fspath"})
_REACHING_ATTRIBUTES = frozenset({"session", "config", "items", "pluginmanager"})


def _item_confined(node: ast.AST) -> bool:
    """Tell whether ``node`` only uses ``item`` through ``add_marker`` and ``fspath`` and never reaches other items."""
    held = {id(item.value) for item in ast.walk(node) if isinstance(item, ast.Attribute)}
    for item in ast.walk(node):
        if isinstance(item, ast.Attribute):
            if item.attr in _REACHING_ATTRIBUTES:
                return False
            if isinstance(item.value, ast.Name) and item.value.id == "item" and item.attr not in _ITEM_ATTRIBUTES:
                return False
        if isinstance(item, ast.Name) and item.id == "item" and isinstance(item.ctx, ast.Load) and id(item) not in held:
            return False
    return True


def _guard(test: ast.expr, here: set[str]) -> bool:
    """Tell whether ``test`` is ``<path of the item>.is_relative_to(<the file's directory>)``."""
    return (
        isinstance(test, ast.Call)
        and isinstance(test.func, ast.Attribute)
        and test.func.attr == "is_relative_to"
        and len(test.args) == 1
        and not test.keywords
        and isinstance(test.args[0], ast.Name)
        and test.args[0].id in here
        and _loads(test.func.value) <= {"Path", "str", "item"}
    )


def _directory_scoped(hook: ast.FunctionDef | ast.AsyncFunctionDef, taint: set[str]) -> bool:  # noqa: C901
    """Tell whether a collection hook only acts on the items under the directory of its own file.

    The shape is narrow on purpose: assignments that never read ``items``, and ``for item in items:`` loops that hold
    only ``if <path>.is_relative_to(Path(__file__).parent):`` blocks (no ``else``) whose body reads no parameter of the
    hook and uses ``item`` only through ``add_marker`` and ``fspath``, never reaching ``session``, ``config`` or another
    item. Whatever else it does, it may act on every item.
    """
    params = {arg.arg for arg in hook.args.args}
    if hook.name != _COLLECTION_HOOK or "items" not in params or "Path" in taint:
        return False
    here: set[str] = set()
    for node in hook.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            continue
        if isinstance(node, ast.Assign) and all(isinstance(target, ast.Name) for target in node.targets):
            targets = {target.id for target in node.targets if isinstance(target, ast.Name)}
            if (
                targets & (params | {"item"})
                or _loads(node.value) & (params | {"item"})
                or not _item_confined(node.value)
            ):
                return False
            if _here(node.value):
                here |= targets
            else:
                here -= targets
            continue
        if not (
            isinstance(node, ast.For)
            and isinstance(node.target, ast.Name)
            and node.target.id == "item"
            and isinstance(node.iter, ast.Name)
            and node.iter.id == "items"
            and not node.orelse
            and node.body
        ):
            return False
        for inner in node.body:
            if not (isinstance(inner, ast.If) and not inner.orelse and _guard(inner.test, here)):
                return False
            if (_loads(inner) | _stores(inner)) & params or not _item_confined(inner):
                return False
    return True


def hook_reach(source: str, affected: Collection[str], known: Collection[str]) -> str:
    """Tell what the ``pytest_*`` hooks of a file do with the changed modules: ``none``, ``scoped`` or ``global``.

    ``affected`` holds the dotted names of the modules the change reaches and ``known`` every dotted module name of the
    project. A hook touches a changed module when its body loads a name an import of one binds, directly or through a
    module-level name derived from it, when it imports one itself, or when it can reach a module without a visible
    import (``importlib``, ``globals``, ...). A touching ``pytest_collection_modifyitems`` of the narrow shape described
    in :func:`_directory_scoped` is ``scoped``; any other touching hook, an unreadable source or an ``import *`` of a
    changed module is ``global``.
    """
    tree = parse(source)
    if tree is None:
        return HOOKS_GLOBAL
    hooks = list(_hooks(tree))
    if not hooks:
        return HOOKS_NONE
    taint = _module_taint(tree, affected, known)
    if taint is None:
        return HOOKS_GLOBAL
    reach = HOOKS_NONE
    for hook in hooks:
        local = _tainted_imports(hook, affected, known)
        if local is None:
            return HOOKS_GLOBAL
        if not _loads(hook) & (taint | local | _DYNAMIC_NAMES):
            continue
        if not _directory_scoped(hook, taint | local):
            return HOOKS_GLOBAL
        reach = HOOKS_SCOPED
    return reach


__all__ = [
    "HOOKS_GLOBAL",
    "HOOKS_NONE",
    "HOOKS_SCOPED",
    "FixtureHost",
    "FixtureUsers",
    "fixture_users",
    "hook_reach",
    "parse",
    "plugin_names",
    "read_host",
]

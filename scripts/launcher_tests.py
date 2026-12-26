"""Which test files start this repository's own launcher, read from what each file uses.

``verify_affected.sh`` gives such a file a weight of its own. The code under ``tests/`` is read, never imported. The
launcher is a path built from ``__file__`` that goes through ``quenching`` and ``bin``. A function, class or constant
takes it when it builds that path, or names something that takes it: in its own module, imported from ``tests``, or a
fixture it asks for (its module, then the ``conftest.py`` files above it and their ``pytest_plugins``). A test file
takes it when one of its tests, or a fixture that runs for them unasked, does.

A mention in a comment or a text is no use, an annotation is none, and neither is ``with helper():`` that binds
nothing of a context manager: the launcher it offers is left there. A launcher reached another way (a relative path
text, an environment variable) is not seen.
"""

from __future__ import annotations

import ast
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

Function = ast.FunctionDef | ast.AsyncFunctionDef


def _last(node: ast.AST) -> str:
    """Return the last name of ``a.b.c`` or ``c``, through a call."""
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _decorator(node: Function, name: str) -> ast.expr | None:
    return next((found for found in node.decorator_list if _last(found) == name), None)


def _autouse(node: ast.stmt) -> bool:
    found = _decorator(node, "fixture") if isinstance(node, Function) else None
    return isinstance(found, ast.Call) and any(
        keyword.arg == "autouse" and isinstance(keyword.value, ast.Constant) and bool(keyword.value.value)
        for keyword in found.keywords
    )


def _texts(node: ast.AST) -> list[str]:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _asked(nodes: Iterable[ast.AST]) -> Iterator[str]:
    """Yield the fixtures ``nodes`` ask for by a text: ``usefixtures`` and ``getfixturevalue``."""
    for call in nodes:
        if isinstance(call, ast.Call) and _last(call) in {"usefixtures", "getfixturevalue"}:
            for argument in call.args:
                yield from _texts(argument)


def _statements(node: ast.AST) -> Iterator[ast.AST]:
    """``node`` and every statement below it; no expression can hold an import."""
    yield node
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, ast.expr):
            yield from _statements(child)


def _walk(node: ast.AST) -> Iterator[ast.AST]:
    """Every node below ``node``, without the annotations."""
    yield node
    for field, value in ast.iter_fields(node):
        if field in {"annotation", "returns"}:
            continue
        for child in value if isinstance(value, list) else [value]:
            if isinstance(child, ast.AST):
                yield from _walk(child)


class Module:
    """The top-level names of one file under ``tests/``: what it defines and what it imports."""

    def __init__(self, path: Path, package: tuple[str, ...]) -> None:
        """Read the file at ``path``, a module of ``package``."""
        tree = ast.parse(path.read_text("utf-8", "replace"))
        self.body = tree.body
        self.defined: dict[str, ast.stmt] = {}
        self.imported: dict[str, tuple[str, str]] = {}
        self.plugins: list[str] = []
        for node in tree.body:
            if isinstance(node, Function | ast.ClassDef):
                self.defined[node.name] = node
            elif isinstance(node, ast.Assign | ast.AnnAssign):
                for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                    if isinstance(target, ast.Name):
                        self.defined[target.id] = node
                        if target.id == "pytest_plugins" and node.value:
                            self.plugins = _texts(node.value)
        self._imports(tree, package)

    def _imports(self, tree: ast.Module, package: tuple[str, ...]) -> None:
        for node in _statements(tree):
            if isinstance(node, ast.ImportFrom):
                base = package[: len(package) + 1 - node.level] if node.level else ()
                module = ".".join([*base, *([node.module] if node.module else [])])
                for alias in node.names:
                    self.imported[alias.asname or alias.name] = (module, alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    self.imported[alias.asname or alias.name] = (alias.name, "")


class Launchers:
    """The answer for the test files of the repository at ``root``."""

    def __init__(self, root: Path) -> None:
        """Read nothing yet: each module is read when a name leads to it."""
        self.root = root
        self.module = cache(self._module)
        self._known: dict[tuple[str, str, bool], bool] = {}

    def starts(self, path: str) -> bool:
        """Whether the test file at ``path``, relative to the root, takes the launcher."""
        name = ".".join(Path(path).with_suffix("").parts)
        found = self.module(name)
        if found is None:
            return False
        tests = [node for node in found.body if isinstance(node, Function) and node.name.startswith("test")]
        marks: list[ast.AST] = [found.defined["pytestmark"]] if "pytestmark" in found.defined else []
        for node in found.body:
            if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                tests += [inner for inner in node.body if isinstance(inner, Function)]
                marks += node.decorator_list
        if any(self._uses(name, node, fixtures=True) for node in tests):
            return True
        if any(self._fixture(name, asked) for mark in marks for asked in _asked(ast.walk(mark))):
            return True
        return any(
            _autouse(node) and self._takes(where, node.name)
            for where in [name, *self._conftests(name)]
            if (module := self.module(where)) is not None
            for node in module.body
            if isinstance(node, Function)
        )

    def _module(self, name: str) -> Module | None:
        parts = name.split(".")
        if parts[0] != "tests":
            return None
        for path, package in (
            (self.root.joinpath(*parts).with_suffix(".py"), tuple(parts[:-1])),
            (self.root.joinpath(*parts, "__init__.py"), tuple(parts)),
        ):
            if path.is_file():
                return Module(path, package)
        return None

    def _conftests(self, name: str) -> list[str]:
        """Return the ``conftest.py`` modules above ``name``, the nearest first, then their plugins."""
        parts = name.split(".")[:-1]
        found = [".".join([*parts[:end], "conftest"]) for end in range(len(parts), 0, -1)]
        plugins = [plugin for one in found if (module := self.module(one)) for plugin in module.plugins]
        return [one for one in [*found, *plugins] if one != name]

    def _takes(self, where: str, name: str, *, anchor: bool = False) -> bool:
        """Whether ``name`` of module ``where`` takes the launcher; with ``anchor``, whether it comes from __file__."""
        key = (where, name, anchor)
        if key not in self._known:
            self._known[key] = False  # a name that leads back to itself adds nothing
            self._known[key] = self._look(where, name, anchor=anchor)
        return self._known[key]

    def _look(self, where: str, name: str, *, anchor: bool) -> bool:
        module = self.module(where)
        if module is None:
            return False
        node = module.defined.get(name)
        if node is None:
            origin, original = module.imported.get(name, ("", ""))
            return bool(original) and self._takes(origin, original, anchor=anchor)
        if anchor:
            return isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None and self._here(where, node)
        fixtures = isinstance(node, Function) and _decorator(node, "fixture") is not None
        return self._uses(where, node, fixtures=fixtures)

    def _here(self, where: str, node: ast.AST) -> bool:
        """Whether ``node`` is built from ``__file__``."""
        return any(
            isinstance(n, ast.Name) and (n.id == "__file__" or self._takes(where, n.id, anchor=True))
            for n in ast.walk(node)
        )

    def _launcher_path(self, where: str, node: ast.AST) -> bool:
        joins = isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)
        if not (joins or (isinstance(node, ast.Call) and _last(node) in {"Path", "join", "joinpath"})):
            return False
        parts = {part for text in _texts(node) for part in text.split("/")}
        return {"quenching", "bin"} <= parts and self._here(where, node)

    def _fixture(self, where: str, name: str) -> bool:
        for one in [where, *self._conftests(where)]:
            module = self.module(one)
            if module is not None and (name in module.defined or name in module.imported):
                return self._takes(one, name)
        return False

    def _left(self, where: str, below: list[ast.AST]) -> set[int]:
        """Return the names of the context managers a ``with`` enters without binding what they offer."""
        module = self.module(where)
        left: set[int] = set()
        for statement in below:
            if not isinstance(statement, ast.With | ast.AsyncWith) or module is None:
                continue
            for item in statement.items:
                call = item.context_expr
                if item.optional_vars is None and isinstance(call, ast.Call) and isinstance(call.func, ast.Name):
                    origin, original = module.imported.get(call.func.id, (where, call.func.id))
                    helper = self.module(origin)
                    found = helper.defined.get(original) if helper else None
                    if isinstance(found, Function) and _decorator(found, "contextmanager") is not None:
                        left.add(id(call.func))
        return left

    def _uses(self, where: str, node: ast.AST, *, fixtures: bool) -> bool:
        module = self.module(where)
        if module is None:
            return False
        below = list(_walk(node))
        own = {n.arg for n in below if isinstance(n, ast.arg)}
        left = self._left(where, below)
        for found in below:
            if isinstance(found, ast.expr) and self._launcher_path(where, found):
                return True
            if isinstance(found, ast.Name) and isinstance(found.ctx, ast.Load):
                if found.id not in own and id(found) not in left and self._takes(where, found.id):
                    return True
            elif isinstance(found, ast.Attribute) and isinstance(found.value, ast.Name):
                origin, original = module.imported.get(found.value.id, ("", ""))
                if origin and self._takes(f"{origin}.{original}".rstrip("."), found.attr):
                    return True
        if not fixtures:
            return False
        asked = {a.arg for a in [*node.args.args, *node.args.kwonlyargs]} if isinstance(node, Function) else set()
        return any(self._fixture(where, name) for name in [*asked, *_asked(below)])

"""A static import graph over a project's Python files, read with :mod:`ast` (nothing is imported).

Every ``.py`` file is a node; a file under a configured root gets the dotted module name its path gives (``src`` makes
``src/pkg/mod.py`` the module ``pkg.mod``). Edges come from ``import`` and ``from ... import`` statements anywhere in
the file (inside functions too), relative imports included, and from quoted strings equal to a known module name, the
form ``importlib.import_module("pkg.mod")`` and plugin lists take. Importing ``a.b.c`` also depends on the package
``__init__`` files of ``a`` and ``a.b``.

A package ``__init__`` declares lazy re-exports (PEP 562) under ``if TYPE_CHECKING:``: those imports are not edges
of the package, so importing ``a.b.c`` does not reach the siblings ``a.b`` re-exports. Importing a re-exported name
(``from a.b import name``) reaches the module that defines it, and binding the package itself (``import a.b``,
``from a import b``, ``from a.b import *`` or its quoted name) reaches every module it re-exports.
"""

from __future__ import annotations

import ast
import re
from collections import deque
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
    from pathlib import Path

_INIT = "__init__"
_TYPE_CHECKING = "TYPE_CHECKING"
#: A one-line string literal; a cheap over-approximation of the string constants of a file.
_LITERAL = re.compile(r"""(["'])([^"'\\\n]{1,300})\1""")


def string_literals(source: str) -> frozenset[str]:
    """Return the one-line quoted strings of ``source`` (comments included: over-matching only selects more)."""
    return frozenset(match.group(2) for match in _LITERAL.finditer(source))


def _statements(body: Iterable[ast.stmt]) -> Iterator[ast.stmt]:
    """Yield every statement that can run, nested blocks included, without visiting expressions.

    The body of ``if TYPE_CHECKING:`` never runs, so its imports are not edges; its ``else`` does run.
    """
    for node in body:
        yield node
        blocks = ("orelse",) if _type_checking(node) else ("body", "orelse", "finalbody", "handlers", "cases")
        for name in blocks:
            value = getattr(node, name, None)
            if isinstance(value, list):
                yield from _statements(cast("list[ast.stmt]", value))


@dataclass(frozen=True)
class ImportGraph:
    """Python files, their module names and the files each one imports."""

    names: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # path -> dotted names (one per root)
    modules: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # dotted name -> paths
    imports: Mapping[str, frozenset[str]] = field(default_factory=dict)  # path -> imported paths
    by_name: Mapping[str, frozenset[str]] = field(default_factory=dict)  # path -> those only a quoted name reaches

    @property
    def paths(self) -> frozenset[str]:
        """Return every Python file of the graph."""
        return frozenset(self.imports)

    def importers(
        self, paths: Iterable[str], *, named: Iterable[str] = (), follow: Callable[[str], bool] | None = None
    ) -> frozenset[str]:
        """Return ``paths``, ``named`` and every file that imports one of them, directly or through other files.

        A change follows one quoted-name edge (see ``by_name``), not a second one: a list of module names that loads
        another list loads it on demand. ``named`` are files whose change is not an import already (they serve or name
        a changed web asset), so they start with that edge used. ``follow`` names the files whose quoted names are
        always followed (tests and conftests).
        """
        reverse: dict[str, set[str]] = {}
        for source, targets in self.imports.items():
            for target in targets:
                reverse.setdefault(target, set()).add(source)
        # path -> whether the change got there through a quoted name; reached by imports alone wins
        seen = {path: True for path in named if path in self.imports}
        seen.update((path, False) for path in paths if path in self.imports)
        queue = deque(seen)
        while queue:
            target = queue.popleft()
            for source in reverse.get(target, ()):
                quoted = target in self.by_name.get(source, ())
                if quoted and seen[target] and not (follow and follow(source)):
                    continue
                state = seen[target] or quoted
                if source not in seen or (seen[source] and not state):
                    seen[source] = state
                    queue.append(source)
        return frozenset(seen)


def _module_name(path: str, root: str) -> str | None:
    relative = PurePosixPath(path)
    if root not in {"", "."}:
        base = PurePosixPath(root)
        if not relative.is_relative_to(base):
            return None
        relative = relative.relative_to(base)
    parts = [*relative.parent.parts, relative.stem]
    if parts[-1] == _INIT:
        parts.pop()
    if not parts or not all(part.isidentifier() for part in parts):
        return None
    return ".".join(parts)


def _with_parents(name: str) -> list[str]:
    parts = name.split(".")
    return [".".join(parts[:index]) for index in range(1, len(parts) + 1)]


def _type_checking(node: ast.stmt) -> bool:
    """Return whether ``node`` is ``if TYPE_CHECKING:`` (or ``if typing.TYPE_CHECKING:``)."""
    if not isinstance(node, ast.If):
        return False
    test = node.test
    return (isinstance(test, ast.Name) and test.id == _TYPE_CHECKING) or (
        isinstance(test, ast.Attribute) and test.attr == _TYPE_CHECKING
    )


def _reexport_statements(path: str, tree: ast.Module) -> list[ast.ImportFrom]:
    """Return the ``from ... import`` statements a package ``__init__`` declares under ``if TYPE_CHECKING:``."""
    if PurePosixPath(path).stem != _INIT:
        return []
    return [
        statement
        for node in tree.body
        if _type_checking(node) and not cast("ast.If", node).orelse
        for statement in cast("ast.If", node).body
        if isinstance(statement, ast.ImportFrom)
    ]


class _Reader:
    def __init__(
        self,
        names: Mapping[str, tuple[str, ...]],
        modules: Mapping[str, tuple[str, ...]],
        declared: Mapping[str, list[ast.ImportFrom]],
    ) -> None:
        self.names = names
        self.modules = modules
        self.declared = declared  # init path -> its TYPE_CHECKING re-export statements
        self._resolved: dict[tuple[str, str], frozenset[str]] = {}

    def _paths(self, name: str) -> tuple[str, ...]:
        return self.modules.get(name, ())

    def _exported(self, init: str, name: str) -> frozenset[str]:
        """Return the files that define ``name`` as a lazy package ``init`` re-exports it (empty if it does not)."""
        key = (init, name)
        if key not in self._resolved:
            self._resolved[key] = frozenset()  # a re-export cycle resolves to what was found before it
            found: set[str] = set()
            for node in self.declared.get(init, ()):
                if any((alias.asname or alias.name) == name for alias in node.names):
                    found |= self._from(init, node, only=name)
            self._resolved[key] = frozenset(found)
        return self._resolved[key]

    def _all_exported(self, init: str) -> set[str]:
        names = {alias.asname or alias.name for node in self.declared.get(init, ()) for alias in node.names}
        return {path for name in names for path in self._exported(init, name)}

    def targets(self, name: str, *, whole: bool = True) -> set[str]:
        """Return the files of ``name`` and its packages; ``whole`` adds what a lazy package re-exports."""
        found = {path for item in _with_parents(name) for path in self._paths(item)}
        if whole:
            for path in self._paths(name):
                found |= self._all_exported(path)
        return found

    def _package(self, path: str, name: str, level: int) -> str | None:
        parts = name.split(".")
        if PurePosixPath(path).stem != _INIT:
            parts = parts[:-1]
        if level - 1 > len(parts):
            return None
        return ".".join(parts[: len(parts) - (level - 1)])

    def _from(self, path: str, node: ast.ImportFrom, only: str | None = None) -> set[str]:
        bases: list[str] = []
        if node.level:
            for name in self.names.get(path, ()):
                package = self._package(path, name, node.level)
                if package is not None:
                    bases.append(".".join(part for part in (package, node.module or "") if part))
        elif node.module:
            bases.append(node.module)
        found: set[str] = set()
        for base in bases:
            if base:
                found |= self.targets(base, whole=False)
            inits = self._paths(base) if base else ()
            for alias in node.names:
                if only is not None and (alias.asname or alias.name) != only:
                    continue
                if alias.name == "*":
                    found |= {path for init in inits for path in self._all_exported(init)}
                    continue
                found |= self.targets(f"{base}.{alias.name}" if base else alias.name)
                found |= {path for init in inits for path in self._exported(init, alias.name)}
        return found

    def read(self, path: str, tree: ast.Module | None, source: str) -> tuple[frozenset[str], frozenset[str]]:
        """Return the files ``path`` imports, and those of them that only a quoted name reaches."""
        if tree is None:
            return frozenset(), frozenset()
        skipped = {id(node) for node in self.declared.get(path, ())}
        found: set[str] = set()
        for node in _statements(tree.body):
            if id(node) in skipped:
                continue
            if isinstance(node, ast.Import):
                for alias in node.names:
                    found |= self.targets(alias.name)
            elif isinstance(node, ast.ImportFrom):
                found |= self._from(path, node)
        quoted: set[str] = set()
        for literal in string_literals(source):
            if literal in self.modules:
                quoted |= self.targets(literal)
        quoted -= found
        found |= quoted
        found.discard(path)
        quoted.discard(path)
        return frozenset(found), frozenset(quoted)


def _parse(path: str, source: str) -> ast.Module | None:
    try:
        return ast.parse(source, filename=path)
    except (SyntaxError, ValueError):
        return None


def build_import_graph(root: Path, files: Iterable[str], python_roots: Sequence[str]) -> ImportGraph:
    """Read every ``.py`` file in ``files`` (relative to ``root``) and return their import graph."""
    paths = sorted(path for path in files if path.endswith(".py"))
    names: dict[str, tuple[str, ...]] = {}
    modules: dict[str, list[str]] = {}
    for path in paths:
        found = tuple(dict.fromkeys(name for item in python_roots if (name := _module_name(path, item))))
        names[path] = found
        for name in found:
            modules.setdefault(name, []).append(path)
    frozen = {name: tuple(items) for name, items in modules.items()}
    sources: dict[str, str] = {}
    trees: dict[str, ast.Module | None] = {}
    for path in paths:
        try:
            sources[path] = (root / path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            sources[path] = ""
        trees[path] = _parse(path, sources[path])
    declared = {path: found for path, tree in trees.items() if tree and (found := _reexport_statements(path, tree))}
    reader = _Reader(names, frozen, declared)
    read = {path: reader.read(path, trees[path], sources[path]) for path in paths}
    imports = {path: found for path, (found, _) in read.items()}
    by_name = {path: quoted for path, (_, quoted) in read.items() if quoted}
    return ImportGraph(names=names, modules=frozen, imports=imports, by_name=by_name)


__all__ = ["ImportGraph", "build_import_graph", "string_literals"]

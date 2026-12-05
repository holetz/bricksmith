"""Import a task module at execution time, keeping relative and absolute project imports working."""

from __future__ import annotations

import hashlib
import importlib.abc
import importlib.machinery
import importlib.util
import sys
import threading
import types
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.errors import ValidationError
from bricksmith.tasks.base import Task

if TYPE_CHECKING:
    from collections.abc import Sequence

_LOCK = threading.RLock()


class _ProjectFinder(importlib.abc.MetaPathFinder):
    """Find top-level modules under the project root, as discovery resolves ``from lib.x import Y``.

    It sits last on ``sys.meta_path``, so an installed or already importable module of the same name
    always wins and a project folder never shadows a package. Loading from another root forgets the
    modules found under the previous one, so two projects never share a ``lib``.
    """

    def __init__(self) -> None:
        self.root: str | None = None
        self.found: set[str] = set()

    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: types.ModuleType | None = None
    ) -> importlib.machinery.ModuleSpec | None:
        """Return the spec of a top-level module found under the project root, else ``None``."""
        del target
        if path is not None or self.root is None:
            return None
        spec = importlib.machinery.PathFinder.find_spec(fullname, [self.root])
        if spec is not None:
            self.found.add(fullname)
        return spec

    def find_over_namespace(self, fullname: str) -> importlib.machinery.ModuleSpec | None:
        """Return the spec of a project folder that ``sys.path`` would resolve to a namespace folder, else ``None``.

        A directory without ``__init__.py`` that another ``sys.path`` entry happens to hold (pywin32 exposes
        ``win32/lib`` on Windows) is no installed package, yet ``PathFinder`` answers with it before the last-place
        finder is asked. A project regular package or module wins over it; two namespace folders are merged, the
        project's first.
        """
        if self.root is None:
            return None
        project = importlib.machinery.PathFinder.find_spec(fullname, [self.root])
        if project is None:
            return None
        other = importlib.machinery.PathFinder.find_spec(fullname)
        if other is None or other.loader is not None:
            return None
        self.found.add(fullname)
        if project.loader is not None:
            return project
        merged = importlib.machinery.ModuleSpec(fullname, None, is_package=True)
        locations = [*(project.submodule_search_locations or ()), *(other.submodule_search_locations or ())]
        merged.submodule_search_locations = list(dict.fromkeys(locations))
        return merged

    def use(self, root: Path) -> None:
        """Resolve from ``root`` from now on; modules found under an earlier root are unloaded."""
        if self.root != str(root):
            for name in list(sys.modules):
                if name.split(".", 1)[0] in self.found:
                    del sys.modules[name]
            self.found.clear()
            self.root = str(root)
        if self not in sys.meta_path:
            sys.meta_path.append(self)
        if _NAMESPACES not in sys.meta_path:
            sys.meta_path.insert(_before_path_finder(), _NAMESPACES)


def _before_path_finder() -> int:
    """Index just before the path-based finder: the stock ``PathFinder`` or the embedder's wrapper of it.

    A Databricks task runs inside IPython, where ``sys.meta_path`` may not list ``PathFinder`` itself; then the
    namespace finder goes right before the project finder, which ``use`` has already appended.
    """
    for index, finder in enumerate(sys.meta_path):
        if finder is importlib.machinery.PathFinder or getattr(finder, "__name__", "") == "PathFinder":
            return index
        if type(finder).__name__ == "PathFinder":
            return index
    return sys.meta_path.index(_FINDER)


class _NamespaceFinder(importlib.abc.MetaPathFinder):
    """Sit just before ``PathFinder`` and answer only for a project folder hidden by a namespace folder."""

    def __init__(self, project: _ProjectFinder) -> None:
        self.project = project

    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: types.ModuleType | None = None
    ) -> importlib.machinery.ModuleSpec | None:
        """Return the project's spec for such a top-level folder, else ``None``."""
        del target
        return None if path is not None else self.project.find_over_namespace(fullname)


_FINDER = _ProjectFinder()
_NAMESPACES = _NamespaceFinder(_FINDER)


def _package(name: str, directory: Path) -> None:
    if name not in sys.modules:
        module = types.ModuleType(name)
        module.__path__ = [str(directory)]
        sys.modules[name] = module


def load_task_class(root: Path, path: str, cls: str) -> type[Task]:
    """Import ``root/path`` under a project-private package name and return the task class ``cls``.

    Parent folders become namespace packages so ``from .helpers import x`` works as discovery assumes,
    and absolute imports of project modules (``from lib.shared import Base``) resolve from ``root``
    when no installed module has that name.
    """
    root = root.resolve()
    parts = Path(path).with_suffix("").parts
    base = f"_bricksmith_project_{hashlib.sha256(str(root).encode()).hexdigest()[:10]}"
    with _LOCK:
        _FINDER.use(root)
        _package(base, root)
        name = base
        directory = root
        for part in parts[:-1]:
            name, directory = f"{name}.{part}", directory / part
            _package(name, directory)
        full = f"{name}.{parts[-1]}"
        if full not in sys.modules:
            file = root / path
            spec = importlib.util.spec_from_file_location(full, file)
            if spec is None or spec.loader is None or not file.is_file():
                msg = f"cannot load the task module {path!r}"
                raise ValidationError(msg)
            module = importlib.util.module_from_spec(spec)
            sys.modules[full] = module
            try:
                spec.loader.exec_module(module)
            except BaseException:
                del sys.modules[full]
                raise
        found = getattr(sys.modules[full], cls, None)
    if not isinstance(found, type) or not issubclass(found, Task) or "declaration" not in vars(found):
        msg = f"{path!r} has no concrete task class {cls!r}"
        raise ValidationError(msg)
    return found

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


_FINDER = _ProjectFinder()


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

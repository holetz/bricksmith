"""Lazy package re-exports (PEP 562): a package names its public objects without importing their submodules.

A package ``__init__.py`` declares its re-exports for type checkers under ``if TYPE_CHECKING:`` and resolves them on
first access::

    if TYPE_CHECKING:
        from bricksmith.pkg.sub import Name

    __all__ = ["Name"]
    __getattr__, __dir__ = lazy_exports(__name__, {"Name": ".sub"})

Targets are relative module names, so the affected-test selector reads the ``TYPE_CHECKING`` block, not the map.

A name that a same-named submodule defines (``render`` from ``.render``) keeps the object, not the submodule, as the
package attribute once that submodule is imported, exactly as an eager ``from .render import render`` did.
"""

from __future__ import annotations

import importlib
import sys
import types
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


#: The names the lazy machinery adds to a package namespace; ``dir()`` leaves them out, as before it existed.
_MACHINERY = frozenset({"__getattr__", "__dir__", "__shadowed__", "lazy_exports", "TYPE_CHECKING"})


class _Package(types.ModuleType):
    """A package whose same-named re-exports survive the import system binding their submodule."""

    __shadowed__: frozenset[str]

    def __setattr__(self, name: str, value: object) -> None:
        if (
            isinstance(value, types.ModuleType)
            and name in self.__shadowed__
            and value.__name__ == f"{self.__name__}.{name}"
            and hasattr(value, name)
        ):
            value = getattr(value, name)
        super().__setattr__(name, value)


def lazy_exports(package: str, exports: Mapping[str, str]) -> tuple[Callable[[str], Any], Callable[[], list[str]]]:
    """Return the module ``__getattr__`` and ``__dir__`` that resolve ``exports`` (name -> relative module)."""
    table = dict(exports)
    module = sys.modules[package]
    shadowed = frozenset(name for name, target in table.items() if target == f".{name}")
    if shadowed:
        module.__class__ = _Package
        module.__dict__["__shadowed__"] = shadowed

    def __getattr__(name: str) -> Any:  # noqa: ANN401, N807 - the module attribute hook of PEP 562
        target = table.get(name)
        if target is None:
            msg = f"module {package!r} has no attribute {name!r}"
            raise AttributeError(msg)
        value = getattr(importlib.import_module(target, package), name)
        setattr(sys.modules[package], name, value)
        return value

    def __dir__() -> list[str]:  # noqa: N807 - the module dir hook of PEP 562
        return sorted({*vars(sys.modules[package]), *table} - _MACHINERY)

    return __getattr__, __dir__


__all__ = ["lazy_exports"]

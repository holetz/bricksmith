"""The fidelity sheet: a TOML map from each requested panel element to the element built for it."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from pathlib import Path

_TOP = frozenset({"version", "dashboard", "element"})
_ELEMENT = frozenset({"requested", "built"})
_DOCUMENT, _VERSION, _DASHBOARD, _ELEMENTS = "document", "version", "dashboard", "element"


@dataclass(frozen=True)
class Entry:
    """One requested element and the id of the built element that satisfies it (empty: none yet)."""

    requested: str
    built: str = ""


@dataclass(frozen=True)
class Sheet:
    """The dashboard file the sheet describes and its entries."""

    dashboard: str
    entries: tuple[Entry, ...]


def _fail(where: str, message: str) -> ConfigError:
    return ConfigError(f"fidelity sheet: {where}: {message}")


def _unknown(table: dict[str, Any], allowed: frozenset[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise _fail(where, f"unknown key(s) {', '.join(unknown)}; expected {', '.join(sorted(allowed))}")


def parse_sheet(data: object) -> Sheet:
    """Validate a parsed sheet document."""
    if not isinstance(data, dict):
        raise _fail(_DOCUMENT, "must be a table")
    _unknown(data, _TOP, _DOCUMENT)
    if data.get("version") != 1:
        raise _fail(_VERSION, "must be 1")
    dashboard = data.get("dashboard")
    if not isinstance(dashboard, str) or not dashboard:
        raise _fail(_DASHBOARD, "must be the path of a Python dashboard file")
    raw = data.get("element", [])
    if not isinstance(raw, list):
        raise _fail(_ELEMENTS, "must be an array of tables")
    entries: list[Entry] = []
    for index, item in enumerate(raw):
        where = f"element[{index}]"
        if not isinstance(item, dict):
            raise _fail(where, "must be a table")
        _unknown(item, _ELEMENT, where)
        requested, built = item.get("requested"), item.get("built", "")
        if not isinstance(requested, str) or not requested.strip():
            raise _fail(where, "requested must be a non-empty string")
        if not isinstance(built, str):
            raise _fail(where, "built must be a string")
        entries.append(Entry(requested.strip(), built.strip()))
    return Sheet(dashboard=dashboard, entries=tuple(entries))


def load_sheet(path: Path) -> Sheet:
    """Read and validate the sheet at ``path``."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        msg = f"{path}: {error}"
        raise ConfigError(msg) from error
    return parse_sheet(data)

"""The ``[registry]`` table of ``bricksmith.toml``: which registry file the default table backend applies to writes."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.errors import ConfigError
from bricksmith.registry.model import load_registry

if TYPE_CHECKING:
    from bricksmith.registry.model import Registry

PROJECT_FILE = "bricksmith.toml"
DEFAULT_FILE = "registry/columns.toml"
_KEYS = frozenset({"file", "writes"})


def project_registry(root: Path | str) -> Registry | None:
    """Return the registry the project's table writes apply, or ``None``.

    ``[registry] file`` names the registry TOML relative to ``root`` (default ``registry/columns.toml``);
    ``[registry] writes = false`` opts the writes out. The default file may be absent; a declared one may not.
    """
    base = Path(root)
    settings = _settings(base / PROJECT_FILE)
    writes = settings.get("writes", True)
    declared = settings.get("file")
    if not isinstance(writes, bool):
        msg = f"{PROJECT_FILE}: [registry] writes must be true or false"
        raise ConfigError(msg)
    if declared is not None and (not isinstance(declared, str) or not declared):
        msg = f"{PROJECT_FILE}: [registry] file must be a non-empty path"
        raise ConfigError(msg)
    if not writes:
        return None
    path = base / (declared or DEFAULT_FILE)
    if not path.is_file():
        if declared is None:
            return None
        msg = f"{PROJECT_FILE}: [registry] file {declared!r} does not exist"
        raise ConfigError(msg)
    return load_registry(path)


def _settings(path: Path) -> dict[str, object]:
    """Return the ``[registry]`` table of ``path``; a missing file or table yields no settings."""
    if not path.is_file():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"{PROJECT_FILE} is not valid TOML: {error}"
        raise ConfigError(msg) from None
    table = data.get("registry", {})
    if not isinstance(table, dict):
        msg = f"{PROJECT_FILE}: [registry] must be a table"
        raise ConfigError(msg)
    unknown = sorted(set(table) - _KEYS)
    if unknown:
        msg = f"{PROJECT_FILE}: [registry] has unknown keys {', '.join(unknown)}; expected file, writes"
        raise ConfigError(msg)
    return dict(table)

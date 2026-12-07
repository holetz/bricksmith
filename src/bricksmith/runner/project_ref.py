"""Resolve ``--project``: a directory, or ``package:<name>`` for a project shipped inside an installed package.

A deployment unit that pins the project's code artifact runs its bricksmith tasks with ``--project package:<name>``;
the project root is then the directory of that installed package, which holds ``bricksmith.toml`` and the task
folders. The package is located without being imported.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

from bricksmith.errors import ConfigError
from bricksmith.tasks.project import PROJECT_FILE

PACKAGE_PREFIX = "package:"


def project_root(reference: str) -> str:
    """Return the project root ``reference`` names: itself, or the directory of the package ``package:<name>`` names."""
    if not reference.startswith(PACKAGE_PREFIX):
        return reference
    name = reference.removeprefix(PACKAGE_PREFIX)
    try:
        spec = importlib.util.find_spec(name) if name.isidentifier() else None
    except (ImportError, ValueError):
        spec = None
    locations = list(spec.submodule_search_locations or ()) if spec is not None else []
    if spec is None or spec.origin is None or not locations:
        msg = f"--project {reference}: no installed regular package {name!r}; install the unit's pinned artifact"
        raise ConfigError(msg)
    root = Path(locations[0])
    if not (root / PROJECT_FILE).is_file():
        msg = f"--project {reference}: the package at {root} holds no {PROJECT_FILE}; ship it inside the artifact"
        raise ConfigError(msg)
    return str(root)


__all__ = ["PACKAGE_PREFIX", "project_root"]

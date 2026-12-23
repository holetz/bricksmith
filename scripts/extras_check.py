"""Import every integration the library's extras declare and name each one that does not import.

Usage: ``uv sync --locked --group remote && uv run python scripts/extras_check.py``. The CI ``extras`` job runs this
before its tests: an integration that is lost there is named here, even when no test would skip or fail for it. The
list is ``[project.optional-dependencies]`` of ``pyproject.toml``. A requirement missing from both tables below fails
the check, so a new extra cannot go unchecked.
"""

from __future__ import annotations

import importlib
import re
import sys
import tomllib
from typing import TYPE_CHECKING

from bootstrap import ROOT

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

#: The module each requirement of the extras is imported by.
MODULES = {
    "databricks-bundles": "databricks.bundles",
    "databricks-connect": "databricks.connect",
    "databricks-sdk": "databricks.sdk",
    "fastapi": "fastapi",
    "jsonschema": "jsonschema",
    "mlflow": "mlflow",
    "numpy": "numpy",
    "psycopg": "psycopg",
    "psycopg-pool": "psycopg_pool",
    "pyarrow": "pyarrow",
    "scikit-learn": "sklearn",
    "uvicorn": "uvicorn",
}
#: The requirements the ``extras`` job does not install, each with the reason: they are not imported.
NOT_INSTALLED = {
    "databricks-feature-engineering": "extra `features`: neither the `dev` nor the `remote` group carries it",
    "keyring": "extra `keyring`: neither the `dev` nor the `remote` group carries it",
}


def requirements() -> list[str]:
    """Read the distribution names the extras declare, without version ranges or their own extras."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    declared = (entry for extra in project["optional-dependencies"].values() for entry in extra)
    return sorted({re.split(r"[^A-Za-z0-9._-]", entry, maxsplit=1)[0].lower() for entry in declared})


def failures(names: Iterable[str], load: Callable[[str], object]) -> list[str]:
    """One line for each requirement that does not import or that neither table knows."""
    found: list[str] = []
    for name in names:
        if name in NOT_INSTALLED:
            continue
        module = MODULES.get(name)
        if module is None:
            found.append(f"{name}: add its module to MODULES, or the reason it is not installed to NOT_INSTALLED")
            continue
        try:
            load(module)
        except Exception as error:  # noqa: BLE001 - whatever stops the import, the integration is not there
            found.append(f"{name}: `import {module}` failed: {type(error).__name__}: {error}")
    return found


def main() -> int:
    """Check the declared requirements and return 1 when one does not import or is unknown."""
    names = requirements()
    found = failures(names, importlib.import_module)
    for line in found:
        print(line)
    for name in names:
        if name in NOT_INSTALLED:
            print(f"not installed, not checked: {name} ({NOT_INSTALLED[name]})")
    if found:
        return 1
    print(f"imported: {', '.join(name for name in names if name not in NOT_INSTALLED)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Physical names for one deploy target: explicit mappings, target overlays, project mappings and prefixes."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from bricksmith.context import NAMING_KEYS
from bricksmith.errors import ConfigError
from bricksmith.tasks.project import PROJECT_FILE, TargetNames

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.tasks.project import Project

_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
_UNSAFE = re.compile(r"[^a-z0-9_]")


def safe_value(value: str) -> str:
    """Lowercase ``value`` and replace every character outside ``[a-z0-9_]`` with ``_``."""
    return _UNSAFE.sub("_", value.strip().lower())


def _expand(prefix: str, values: Mapping[str, str], where: str) -> str:
    def substitute(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in NAMING_KEYS:
            *others, last = (f"{{{name}}}" for name in NAMING_KEYS)
            msg = f"{where}: unknown placeholder {{{key}}}; use {', '.join(others)} or {last}"
            raise ConfigError(msg)
        value = safe_value(values.get(key, ""))
        if not value:
            msg = f"{where}: {{{key}}} has no value; set BRICKSMITH_{key.upper()}"
            raise ConfigError(msg)
        return value

    return _PLACEHOLDER.sub(substitute, prefix)


@dataclass(frozen=True)
class Naming:
    """How logical catalogs and schemas become physical ones for one target (``""`` is no target).

    An explicit (context) mapping wins verbatim; otherwise the target's mapping, the project mapping or
    the logical name, with the target's prefix in front.
    """

    target: str = ""
    catalogs: Mapping[str, str] = field(default_factory=dict)
    schemas: Mapping[str, str] = field(default_factory=dict)
    catalog_prefix: str = ""
    schema_prefix: str = ""
    explicit_catalogs: Mapping[str, str] = field(default_factory=dict)
    explicit_schemas: Mapping[str, str] = field(default_factory=dict)

    def catalog(self, logical: str) -> str:
        """Return the physical catalog of ``logical``."""
        if logical in self.explicit_catalogs:
            return self.explicit_catalogs[logical]
        return self.catalog_prefix + self.catalogs.get(logical, logical)

    def schema(self, logical: str) -> str:
        """Return the physical schema of ``logical``."""
        if logical in self.explicit_schemas:
            return self.explicit_schemas[logical]
        return self.schema_prefix + self.schemas.get(logical, logical)

    def physical(self, logical: str) -> str:
        """Return the physical ``catalog.schema.name`` of a qualified logical name."""
        catalog, schema, name = logical.split(".")
        return f"{self.catalog(catalog)}.{self.schema(schema)}.{name}"


def resolve_naming(
    project: Project,
    target: str | None = None,
    *,
    values: Mapping[str, str] | None = None,
    catalogs: Mapping[str, str] | None = None,
    schemas: Mapping[str, str] | None = None,
) -> Naming:
    """Return the naming of ``target``; a target the project does not declare names like no target.

    ``values`` supplies the ``{user}``, ``{branch}``, ``{workitem}`` and ``{variant}`` placeholders;
    ``catalogs``/``schemas`` are the explicit mappings that override everything.
    """
    declared = project.targets.get(target or "") or TargetNames(name=target or "")
    where = f"{PROJECT_FILE}: [targets.{declared.name}]"
    return Naming(
        target=target or "",
        catalogs={**project.catalogs, **declared.catalogs},
        schemas={**project.schemas, **declared.schemas},
        catalog_prefix=_expand(declared.catalog_prefix, values or {}, where),
        schema_prefix=_expand(declared.schema_prefix, values or {}, where),
        explicit_catalogs=dict(catalogs or {}),
        explicit_schemas=dict(schemas or {}),
    )


def read_levels(project: Project, naming: Naming, *, values: Mapping[str, str] | None = None) -> tuple[Naming, ...]:
    """Return ``naming`` followed by each of its target's ``read_fallback`` targets, or ``()`` when it declares none."""
    declared = project.targets.get(naming.target)
    if declared is None or not declared.read_fallback:
        return ()
    return (naming, *(resolve_naming(project, name, values=values) for name in declared.read_fallback))

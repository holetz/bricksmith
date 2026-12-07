"""Staged runs: write every output to a staging name and let later tasks of the same run read it.

A staged run (``bricksmith run apply --stage``) leaves every consumed table as it was. Each table a
running task writes is written instead to a staging name derived from its consumed physical name:

```toml
[staging]                       # optional; these are the defaults
schema_suffix = "_staging"      # core.sales.orders -> core.sales_staging.orders
catalog = ""                    # a catalog for every staging table (default: the consumed table's catalog)
```

The rule is recorded in the plan, so a reviewed staged plan re-validates offline and goes stale when
the rule changes. Publishing staged tables to their consumed names is a separate step.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.errors import ConfigError
from bricksmith.tasks.project import PROJECT_FILE

if TYPE_CHECKING:
    from collections.abc import Mapping

#: The suffix added to the consumed schema when ``[staging]`` does not name one.
DEFAULT_SCHEMA_SUFFIX = "_staging"
_KEYS = {"schema_suffix", "catalog"}
_WHERE = f"{PROJECT_FILE}: [staging]"
_SUFFIX = re.compile(r"[a-z0-9_]+")
_CATALOG = re.compile(r"[A-Za-z0-9_]+")


@dataclass(frozen=True)
class StagingRule:
    """How a consumed physical name becomes its staging name: a schema suffix and an optional catalog."""

    schema_suffix: str = DEFAULT_SCHEMA_SUFFIX
    catalog: str = ""

    def __post_init__(self) -> None:
        """Refuse a suffix or catalog that cannot form an identifier."""
        if not _SUFFIX.fullmatch(self.schema_suffix):
            msg = f"{_WHERE}: schema_suffix must be non-empty and use only [a-z0-9_], got {self.schema_suffix!r}"
            raise ConfigError(msg)
        if self.catalog and not _CATALOG.fullmatch(self.catalog):
            msg = f"{_WHERE}: catalog must be an identifier, got {self.catalog!r}"
            raise ConfigError(msg)

    def name(self, physical: str) -> str:
        """Return the staging name of ``physical`` (``catalog.schema.table``)."""
        parts = physical.split(".")
        if len(parts) != 3 or not all(parts):  # noqa: PLR2004 - catalog, schema, table
            msg = f"cannot stage {physical!r}: a staged table needs a catalog.schema.table name"
            raise ConfigError(msg)
        catalog, schema, table = parts
        return f"{self.catalog or catalog}.{schema}{self.schema_suffix}.{table}"

    def to_dict(self) -> dict[str, str]:
        """Return the serializable form recorded in a plan."""
        return {"catalog": self.catalog, "schema_suffix": self.schema_suffix}

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> StagingRule:
        """Rebuild a rule from :meth:`to_dict` output."""
        return cls(str(data.get("schema_suffix", DEFAULT_SCHEMA_SUFFIX)), str(data.get("catalog", "")))


def parse_staging(table: object) -> StagingRule:
    """Return the rule a ``[staging]`` table declares; unknown keys and non-string values are refused."""
    if not isinstance(table, dict):
        msg = f"{_WHERE} must be a table"
        raise ConfigError(msg)
    unknown = sorted(set(table) - _KEYS)  # pyright: ignore[reportUnknownArgumentType]
    if unknown:
        msg = f"{_WHERE}: unknown keys {', '.join(unknown)}; expected {', '.join(sorted(_KEYS))}"
        raise ConfigError(msg)
    suffix = table.get("schema_suffix", DEFAULT_SCHEMA_SUFFIX)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    catalog = table.get("catalog", "")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if not isinstance(suffix, str) or not isinstance(catalog, str):
        msg = f"{_WHERE}: schema_suffix and catalog must be strings"
        raise ConfigError(msg)
    return StagingRule(suffix, catalog.strip())


def load_staging(project_root: Path | str = ".") -> StagingRule:
    """Return the project's staging rule: ``[staging]`` of ``bricksmith.toml``, else the defaults."""
    path = Path(project_root) / PROJECT_FILE
    if not path.is_file():
        return StagingRule()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"{PROJECT_FILE} is not valid TOML: {error}"
        raise ConfigError(msg) from None
    return parse_staging(data["staging"]) if "staging" in data else StagingRule()

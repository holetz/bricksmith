"""Execution slices: run a project on part of its data by filtering reads and narrowing writes.

A project declares one slice dimension and, per table, the column that owns it:

```toml
[slice]
dimension = "region"

[slice.tables]
"sales.orders" = "region_code"      # a read reference, a target name or a physical name -> its column
"sales.daily_totals" = "region"

[slice.defaults]                     # optional: the selection a target runs with when none is given
dev = "@pilot"
prod = "all"

[slice.sets]                         # optional: named value lists for selections too long to type
pilot = ["north", "south"]
```

A selection is ``all`` (explicitly everything), ``@<set>`` (a declared set) or ``a,b,c`` (values). An empty
selection is an error: no layer ever turns "nothing selected" into a full run.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

from bricksmith.errors import ConfigError, ValidationError
from bricksmith.tasks.project import PROJECT_FILE, load_project

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.context import ExecutionContext

#: The selection that runs every value of the dimension.
ALL = "all"
#: The prefix of a selection that names a declared set.
SET_PREFIX = "@"
#: The environment variable read when no ``--slice`` argument is given.
KEY_SLICE = "BRICKSMITH_SLICE"
#: The table properties that record the scope of a table's last write.
PROPERTY_PREFIX = "bricksmith.slice."
_KEYS = {"dimension", "tables", "defaults", "sets"}
_WHERE = f"{PROJECT_FILE}: [slice]"


@dataclass(frozen=True)
class SliceConfig:
    """The project's slice dimension, the column that owns it per table, target defaults and named sets."""

    dimension: str
    tables: Mapping[str, str]
    defaults: Mapping[str, str] = field(default_factory=dict)
    sets: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class ExecutionSlice:
    """The slice a run uses: its dimension, the selected values (empty: all) and the declared table columns."""

    dimension: str
    values: tuple[str, ...]
    selection: str
    tables: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Freeze the table mapping."""
        object.__setattr__(self, "tables", MappingProxyType(dict(sorted(self.tables.items()))))

    @property
    def everything(self) -> bool:
        """Tell whether this slice selects every value (``all``)."""
        return not self.values

    def column_of(self, *names: str) -> str | None:
        """Return the column that owns the dimension in the first declared name of ``names``, else ``None``."""
        for name in names:
            if name in self.tables:
                return self.tables[name]
        return None

    def label(self) -> str:
        """Return the values as recorded on a table: ``all`` or the comma-joined values."""
        return ALL if self.everything else ",".join(self.values)

    def scope(self, column: str) -> dict[str, object]:
        """Return the write option that narrows a write of a table whose slice column is ``column``."""
        return {"dimension": self.dimension, "column": column, "values": list(self.values), "selection": self.selection}

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {"dimension": self.dimension, "selection": self.selection, "values": list(self.values)}


def _identifier(value: object, what: str) -> str:
    if not isinstance(value, str) or not value.strip() or not value.replace("_", "a").isalnum():
        msg = f"{_WHERE}: {what} must be an identifier, got {value!r}"
        raise ConfigError(msg)
    return value


def _sub_table(table: Mapping[str, object], key: str) -> dict[str, object]:
    value = table.get(key, {})
    if not isinstance(value, dict):
        msg = f"{_WHERE}: {key} must be a table"
        raise ConfigError(msg)
    return {str(k): v for k, v in value.items()}  # pyright: ignore[reportUnknownVariableType]


def _set_values(name: str, value: object) -> tuple[str, ...]:
    items = value if isinstance(value, list) else None
    values = tuple(str(item).strip() for item in items or [] if isinstance(item, str) and item.strip())  # pyright: ignore[reportUnknownVariableType]
    if items is None or not values or len(values) != len(items):  # pyright: ignore[reportUnknownArgumentType]
        msg = f"{_WHERE}: set {name!r} must be a non-empty list of non-empty strings"
        raise ConfigError(msg)
    return values


def parse_slice_config(table: object, targets: tuple[str, ...] | None = None) -> SliceConfig:
    """Validate a ``[slice]`` table; ``targets`` (when given) are the declared target names a default may use."""
    if not isinstance(table, dict):
        msg = f"{_WHERE} must be a table"
        raise ConfigError(msg)
    data: dict[str, object] = {str(k): v for k, v in table.items()}  # pyright: ignore[reportUnknownVariableType]
    unknown = sorted(set(data) - _KEYS)
    if unknown:
        msg = f"{_WHERE}: unknown keys {', '.join(unknown)}; expected {', '.join(sorted(_KEYS))}"
        raise ConfigError(msg)
    dimension = _identifier(data.get("dimension"), "dimension")
    tables = {
        name: _identifier(column, f"the column of {name!r}") for name, column in _sub_table(data, "tables").items()
    }
    if not tables:
        msg = f"{_WHERE}: tables must map at least one table to the column that holds {dimension}"
        raise ConfigError(msg)
    sets = {
        _identifier(name, "a set name"): _set_values(name, value) for name, value in _sub_table(data, "sets").items()
    }
    defaults: dict[str, str] = {}
    for target, selection in _sub_table(data, "defaults").items():
        if targets is not None and target not in targets:
            msg = f"{_WHERE}: defaults name target {target!r}, which is not declared under [targets]"
            raise ConfigError(msg)
        if isinstance(selection, list) and all(isinstance(item, str) for item in selection):  # pyright: ignore[reportUnknownVariableType]
            text: object = ",".join(selection)  # pyright: ignore[reportUnknownArgumentType]
        else:
            text = selection
        if not isinstance(text, str):
            msg = f"{_WHERE}: the default of {target!r} must be a selection string or a list of values"
            raise ConfigError(msg)
        defaults[target] = text
    config = SliceConfig(
        dimension, dict(sorted(tables.items())), dict(sorted(defaults.items())), dict(sorted(sets.items()))
    )
    for target, text in defaults.items():
        try:
            parse_selection(text, config)
        except ValidationError as error:
            msg = f"{_WHERE}: the default of {target!r} is invalid: {error.message}"
            raise ConfigError(msg) from None
    return config


def load_slice_config(root: Path | str = ".") -> SliceConfig | None:
    """Return the project's slice declaration, or ``None`` when ``bricksmith.toml`` declares no ``[slice]``."""
    path = Path(root) / PROJECT_FILE
    if not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"{PROJECT_FILE} is not valid TOML: {error}"
        raise ConfigError(msg) from None
    table = data.get("slice")
    if table is None:
        return None
    return parse_slice_config(table, tuple(load_project(root).targets))


def parse_selection(text: str, config: SliceConfig) -> ExecutionSlice:
    """Turn ``all``, ``@<set>`` or ``a,b,c`` into the slice of ``config``; an empty selection is refused."""
    selection = text.strip()
    if selection == ALL:
        return ExecutionSlice(config.dimension, (), ALL, config.tables)
    if selection.startswith(SET_PREFIX):
        name = selection[len(SET_PREFIX) :]
        if name not in config.sets:
            known = ", ".join(SET_PREFIX + n for n in config.sets) or "none declared"
            msg = f"slice set {name!r} is not declared under [slice.sets] (known: {known})"
            raise ConfigError(msg)
        return ExecutionSlice(config.dimension, config.sets[name], selection, config.tables)
    values = tuple(dict.fromkeys(item.strip() for item in selection.split(",") if item.strip()))
    if not values:
        msg = f"the slice selection {text!r} is empty; give values (a,b), a set (@name) or {ALL!r} to run everything"
        raise ValidationError(msg)
    return ExecutionSlice(config.dimension, values, ",".join(values), config.tables)


def with_slice(
    execution: ExecutionContext,
    project_root: Path | str = ".",
    selection: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> ExecutionContext:
    """Return ``execution`` carrying the project's slice: ``selection`` > ``BRICKSMITH_SLICE`` > the target default.

    A project without ``[slice]`` keeps ``execution`` unchanged and refuses a selection. A project with one needs a
    selection from some layer: nothing selected is an error, never a full run (``all`` is the explicit everything).
    """
    config = load_slice_config(project_root)
    process = os.environ if environ is None else environ
    if selection is not None:
        text, source = selection, "--slice"
    elif process.get(KEY_SLICE, "").strip():
        text, source = process[KEY_SLICE], KEY_SLICE
    else:
        text, source = None, ""
    if config is None:
        if text is not None:
            msg = f"{source} selects a slice, but {PROJECT_FILE} declares no [slice]"
            raise ConfigError(msg)
        return execution
    if text is None:
        target = execution.bundle_target or ""
        if target not in config.defaults:
            msg = (
                f"this project declares a {config.dimension!r} slice and target {target or '(none)'!r} has no default; "
                f"pass --slice VALUES, --slice @SET or --slice {ALL} (or set {KEY_SLICE})"
            )
            raise ConfigError(msg)
        text = config.defaults[target]
    return replace(execution, slice=parse_selection(text, config))

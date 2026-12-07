"""The ``[consumption]`` table of ``bricksmith.toml``: which scopes each consumer kind may read."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from pathlib import Path

PROJECT_FILE = "bricksmith.toml"
#: The consumer kinds a project can bound.
KINDS = ("dashboard", "genie_space", "semantic_model")
_TOP = frozenset({"governance", "dashboards", *KINDS})
_KIND = frozenset({"scopes", "readers"})
_SEMANTIC = frozenset({*_KIND, "model"})
_MODEL = frozenset({"name", "tables"})


@dataclass(frozen=True)
class KindConfig:
    """The readable ``scopes`` of one consumer kind and the ``readers`` that must hold read access to them."""

    scopes: tuple[str, ...] = ()
    readers: tuple[str, ...] = ()


@dataclass(frozen=True)
class SemanticModel:
    """A semantic model declared by name with the tables it reads."""

    name: str
    tables: tuple[str, ...]


@dataclass(frozen=True)
class ConsumptionConfig:
    """Everything ``[consumption]`` declares."""

    governance: str = ""
    dashboards: tuple[str, ...] = ()
    kinds: dict[str, KindConfig] = field(default_factory=dict)
    models: tuple[SemanticModel, ...] = ()

    def kind(self, name: str) -> KindConfig:
        """Return the configuration of ``name``; a kind that is not declared has no scopes and no readers."""
        return self.kinds.get(name, KindConfig())


def _fail(where: str, message: str) -> ConfigError:
    return ConfigError(f"{PROJECT_FILE}: {where}: {message}")


def _table(value: object, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _fail(where, "must be a table")
    return value


def _strings(table: dict[str, Any], key: str, where: str) -> tuple[str, ...]:
    value = table.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise _fail(where, f"{key} must be a list of non-empty strings")
    return tuple(value)


def _reject_unknown(table: dict[str, Any], allowed: frozenset[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise _fail(where, f"unknown key(s) {', '.join(unknown)}; expected {', '.join(sorted(allowed))}")


def _models(value: object, where: str) -> tuple[SemanticModel, ...]:
    if not isinstance(value, list):
        raise _fail(where, "model must be an array of tables")
    models: list[SemanticModel] = []
    for index, raw in enumerate(value):
        entry = f"{where}.model[{index}]"
        table = _table(raw, entry)
        _reject_unknown(table, _MODEL, entry)
        name = table.get("name")
        if not isinstance(name, str) or not name:
            raise _fail(entry, "name must be a non-empty string")
        models.append(SemanticModel(name=name, tables=_strings(table, "tables", entry)))
    if len({model.name for model in models}) != len(models):
        raise _fail(where, "a semantic model name is declared twice")
    return tuple(models)


def parse_config(table: object) -> ConsumptionConfig:
    """Validate a ``[consumption]`` table."""
    where = "[consumption]"
    data = _table(table, where)
    _reject_unknown(data, _TOP, where)
    governance = data.get("governance", "")
    if not isinstance(governance, str):
        raise _fail(where, "governance must be a path string")
    kinds: dict[str, KindConfig] = {}
    models: tuple[SemanticModel, ...] = ()
    for kind in KINDS:
        if kind not in data:
            continue
        entry = f"[consumption.{kind}]"
        section = _table(data[kind], entry)
        _reject_unknown(section, _SEMANTIC if kind == "semantic_model" else _KIND, entry)
        kinds[kind] = KindConfig(scopes=_strings(section, "scopes", entry), readers=_strings(section, "readers", entry))
        if kind == "semantic_model" and "model" in section:
            models = _models(section["model"], entry)
    return ConsumptionConfig(
        governance=governance, dashboards=_strings(data, "dashboards", where), kinds=kinds, models=models
    )


def load_config(project: Path) -> ConsumptionConfig | None:
    """Read ``[consumption]`` from ``project/bricksmith.toml``; ``None`` when the file or the table is absent."""
    path = project / PROJECT_FILE
    if not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"{path}: {error}"
        raise ConfigError(msg) from error
    if "consumption" not in data:
        return None
    return parse_config(data["consumption"])

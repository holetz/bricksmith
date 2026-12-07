"""The ``bricksmith.toml`` settings used by discovery and graph validation."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Mapping

PROJECT_FILE = "bricksmith.toml"
DEFAULT_CATALOGS_ROOT = "catalogs"
TARGET_NAME = re.compile(r"[a-z][a-z0-9_-]*")
_TARGET_KEYS = {
    "catalog_prefix",
    "schema_prefix",
    "read_fallback",
    "mappings",
    "protected",
    "origins",
    "branch",
    "marker",
    "compute",
    "origin_compute",
    "genie_min_pass_rate",
    "genie_recreate",
}
_GENIE_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_]*")


@dataclass(frozen=True)
class TargetNames:
    """How one deploy target changes physical names, and which targets its reads may fall back to."""

    name: str
    catalogs: Mapping[str, str] = field(default_factory=dict)
    schemas: Mapping[str, str] = field(default_factory=dict)
    catalog_prefix: str = ""
    schema_prefix: str = ""
    read_fallback: tuple[str, ...] = ()
    protected: bool = False
    origins: tuple[str, ...] = ()
    branch: str = ""
    marker: str = ""
    compute: tuple[str, ...] = ()
    origin_compute: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    genie_min_pass_rate: float | None = None
    genie_recreate: tuple[str, ...] = ()


@dataclass(frozen=True)
class Exemption:
    """A dated waiver for one validation rule on matching subjects (``*`` is the only wildcard)."""

    rule: str
    subject: str
    reason: str
    expires: date

    def matches(self, code: str, subject: str) -> bool:
        """Tell whether this exemption covers a diagnostic."""
        pattern = ".*".join(re.escape(part) for part in self.subject.split("*"))
        return code == self.rule and re.fullmatch(pattern, subject) is not None


@dataclass(frozen=True)
class Project:
    """Where tasks live and how logical names map to physical ones."""

    root: Path
    catalogs_root: str = DEFAULT_CATALOGS_ROOT
    exclude: tuple[str, ...] = ()
    catalogs: Mapping[str, str] = field(default_factory=dict)
    schemas: Mapping[str, str] = field(default_factory=dict)
    exemptions: tuple[Exemption, ...] = ()
    targets: Mapping[str, TargetNames] = field(default_factory=dict)

    @property
    def catalogs_path(self) -> Path:
        """Return the directory holding ``<catalog>/<schema>`` folders."""
        return self.root / self.catalogs_root


def _table(data: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        msg = f"{PROJECT_FILE}: [{key}] must be a table"
        raise ConfigError(msg)
    return value


def _names(data: Mapping[str, Any], key: str) -> dict[str, str]:
    table = _table(data, key)
    if not all(isinstance(value, str) and value for value in table.values()):
        msg = f"{PROJECT_FILE}: [mappings.{key}] values must be non-empty strings"
        raise ConfigError(msg)
    return dict(sorted(table.items()))


def _protection(where: str, table: Mapping[str, Any]) -> tuple[bool, tuple[str, ...]]:
    """Read ``protected`` and ``origins``; a protected target needs at least one origin and others declare none."""
    protected = table.get("protected", False)
    if not isinstance(protected, bool):
        msg = f"{where}: protected must be true or false"
        raise ConfigError(msg)
    origins = table.get("origins", [])
    if not isinstance(origins, list) or not all(isinstance(item, str) and item.strip() for item in origins):
        msg = f"{where}: origins must be a list of non-empty principal names"
        raise ConfigError(msg)
    if protected and not origins:
        msg = f"{where}: a protected target must declare origins, the principals allowed to write or deploy to it"
        raise ConfigError(msg)
    if origins and not protected:
        msg = f"{where}: origins apply only to a protected target; set protected = true or remove them"
        raise ConfigError(msg)
    return protected, tuple(dict.fromkeys(item.strip() for item in origins))


def _deploy_source(where: str, table: Mapping[str, Any], *, protected: bool) -> tuple[str, str]:
    """Read ``branch`` and ``marker``: deploy-guard settings that only a protected target may declare."""
    values = {key: table.get(key, "") for key in ("branch", "marker")}
    if not all(isinstance(value, str) and (value == value.strip()) for value in values.values()):
        msg = f"{where}: branch and marker must be strings without surrounding spaces"
        raise ConfigError(msg)
    if any(values.values()) and not protected:
        msg = f"{where}: branch and marker apply only to a protected target; set protected = true or remove them"
        raise ConfigError(msg)
    if values["marker"] and not values["marker"].startswith("/"):
        msg = f"{where}: marker must be an absolute workspace path"
        raise ConfigError(msg)
    return values["branch"], values["marker"]


def _genie_promotion(where: str, table: Mapping[str, Any], *, protected: bool) -> tuple[float | None, tuple[str, ...]]:
    """Read ``genie_min_pass_rate`` and ``genie_recreate``, the Genie promotion settings of a protected target."""
    present = [key for key in ("genie_min_pass_rate", "genie_recreate") if key in table]
    if present and not protected:
        msg = f"{where}: {' and '.join(present)} apply only to a protected target; set protected = true or remove them"
        raise ConfigError(msg)
    rate = table.get("genie_min_pass_rate")
    if rate is not None and (isinstance(rate, bool) or not isinstance(rate, int | float) or not 0 <= rate <= 1):
        msg = f"{where}: genie_min_pass_rate must be a number from 0 to 1"
        raise ConfigError(msg)
    keys = table.get("genie_recreate", [])
    if not isinstance(keys, list) or not all(isinstance(key, str) and _GENIE_KEY.fullmatch(key) for key in keys):
        msg = f"{where}: genie_recreate must be a list of Genie space keys (letters, digits, underscores)"
        raise ConfigError(msg)
    return (None if rate is None else float(rate)), tuple(dict.fromkeys(keys))


def _compute_list(where: str, key: str, value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(item, str) and item.strip() for item in value):
        msg = f"{where}: {key} must be a non-empty list of compute names (serverless, cluster:<id>, job-cluster:<key>)"
        raise ConfigError(msg)
    return tuple(dict.fromkeys(item.strip() for item in value))


def _compute_policy(where: str, table: Mapping[str, Any]) -> tuple[tuple[str, ...], dict[str, tuple[str, ...]]]:
    """Read ``compute`` (allowed for every caller) and ``origin_compute`` (a list per origin that replaces it)."""
    allowed = _compute_list(where, "compute", table["compute"]) if "compute" in table else ()
    raw = table.get("origin_compute", {})
    if not isinstance(raw, dict):
        msg = f"{where}: origin_compute must be a table of origin = [compute names]"
        raise ConfigError(msg)
    per_origin = {
        str(origin).strip(): _compute_list(where, f"origin_compute.{origin}", names)
        for origin, names in sorted(raw.items())
    }
    if not all(per_origin):
        msg = f"{where}: origin_compute needs non-empty origin names"
        raise ConfigError(msg)
    return allowed, per_origin


def _target(name: str, table: object) -> TargetNames:
    where = f"{PROJECT_FILE}: [targets.{name}]"
    if not TARGET_NAME.fullmatch(name):
        msg = f"{where}: a target name must match [a-z][a-z0-9_-]*"
        raise ConfigError(msg)
    if not isinstance(table, dict):
        msg = f"{where} must be a table"
        raise ConfigError(msg)
    unknown = sorted(set(table) - _TARGET_KEYS)
    if unknown:
        msg = f"{where}: unknown keys {', '.join(unknown)}; expected {', '.join(sorted(_TARGET_KEYS))}"
        raise ConfigError(msg)
    prefixes = {key: table.get(key, "") for key in ("catalog_prefix", "schema_prefix")}
    if not all(isinstance(value, str) for value in prefixes.values()):
        msg = f"{where}: catalog_prefix and schema_prefix must be strings"
        raise ConfigError(msg)
    fallback = table.get("read_fallback", [])
    if not isinstance(fallback, list) or not all(isinstance(item, str) and item for item in fallback):
        msg = f"{where}: read_fallback must be a list of target names"
        raise ConfigError(msg)
    mappings = table.get("mappings", {})
    if not isinstance(mappings, dict) or set(mappings) - {"catalogs", "schemas"}:
        msg = f"{where}: mappings holds only catalogs and schemas tables"
        raise ConfigError(msg)
    protected, origins = _protection(where, table)
    branch, marker = _deploy_source(where, table, protected=protected)
    compute, origin_compute = _compute_policy(where, table)
    min_pass_rate, recreate = _genie_promotion(where, table, protected=protected)
    return TargetNames(
        name=name,
        catalogs=_names(mappings, "catalogs"),
        schemas=_names(mappings, "schemas"),
        catalog_prefix=str(prefixes["catalog_prefix"]),
        schema_prefix=str(prefixes["schema_prefix"]),
        read_fallback=tuple(fallback),
        protected=protected,
        origins=origins,
        branch=branch,
        marker=marker,
        compute=compute,
        origin_compute=origin_compute,
        genie_min_pass_rate=min_pass_rate,
        genie_recreate=recreate,
    )


def _targets(data: Mapping[str, Any]) -> dict[str, TargetNames]:
    targets = {name: _target(name, table) for name, table in sorted(_table(data, "targets").items())}
    for target in targets.values():
        where = f"{PROJECT_FILE}: [targets.{target.name}] read_fallback"
        for level in target.read_fallback:
            if level == target.name or level not in targets:
                msg = f"{where} names {level!r}, not another declared target"
                raise ConfigError(msg)
        if len(set(target.read_fallback)) != len(target.read_fallback):
            msg = f"{where} repeats a target"
            raise ConfigError(msg)
    return targets


def _exemption(entry: object) -> Exemption:
    if not isinstance(entry, dict):
        msg = f"{PROJECT_FILE}: each [[exemptions]] entry must be a table"
        raise ConfigError(msg)
    texts = {key: entry.get(key) for key in ("rule", "subject", "reason")}
    if not all(isinstance(value, str) and value.strip() for value in texts.values()):
        msg = f"{PROJECT_FILE}: an exemption needs non-empty rule, subject and reason"
        raise ConfigError(msg)
    expires = entry.get("expires")
    if not isinstance(expires, date):
        msg = f"{PROJECT_FILE}: exemption for {texts['subject']!r} needs an expires date (expires = 2027-01-31)"
        raise ConfigError(msg)
    return Exemption(
        rule=str(texts["rule"]), subject=str(texts["subject"]), reason=str(texts["reason"]), expires=expires
    )


def load_project(root: Path | str = ".") -> Project:
    """Read ``bricksmith.toml`` under ``root``; a missing file yields the defaults.

    Only the ``[tasks]``, ``[mappings]``, ``[targets]`` and ``[[exemptions]]`` tables are read
    here; other capabilities own their own tables.
    """
    base = Path(root)
    path = base / PROJECT_FILE
    if not path.is_file():
        return Project(root=base)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"{PROJECT_FILE} is not valid TOML: {error}"
        raise ConfigError(msg) from None
    tasks = _table(data, "tasks")
    catalogs_root = tasks.get("root", DEFAULT_CATALOGS_ROOT)
    exclude = tasks.get("exclude", [])
    if not isinstance(catalogs_root, str) or not catalogs_root:
        msg = f"{PROJECT_FILE}: tasks.root must be a relative directory name"
        raise ConfigError(msg)
    if not isinstance(exclude, list) or not all(isinstance(item, str) for item in exclude):
        msg = f"{PROJECT_FILE}: tasks.exclude must be a list of glob patterns"
        raise ConfigError(msg)
    mappings = _table(data, "mappings")
    exemptions = data.get("exemptions", [])
    if not isinstance(exemptions, list):
        msg = f"{PROJECT_FILE}: exemptions must be an array of tables"
        raise ConfigError(msg)
    return Project(
        root=base,
        catalogs_root=catalogs_root,
        exclude=tuple(exclude),
        catalogs=_names(mappings, "catalogs"),
        schemas=_names(mappings, "schemas"),
        exemptions=tuple(_exemption(entry) for entry in exemptions),
        targets=_targets(data),
    )

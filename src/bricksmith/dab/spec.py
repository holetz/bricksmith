"""Bundle and job declarations: Python dataclasses or the ``[bundle]``/``[jobs]`` tables of ``bricksmith.toml``."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, cast

from bricksmith.errors import ConfigError
from bricksmith.params import validate_parameters
from bricksmith.tasks.project import PROJECT_FILE

if TYPE_CHECKING:
    from collections.abc import Mapping

NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
DEFAULT_ENVIRONMENT_VERSION = "3"
COMPUTE_SERVERLESS = "serverless"
VERSION_PLACEHOLDER = "{version}"
#: A version a unit pins: starts with a digit, then the characters of a PEP 440 or local version.
VERSION = re.compile(r"[0-9][0-9A-Za-z.!+_-]*")
PACKAGE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True)
class ScopeOptions:
    """Per-catalog or per-schema choices; ``managed=None`` means the bundle-wide default."""

    managed: bool | None = None
    owner: str = ""
    comment: str = ""
    targets: tuple[str, ...] = ()


@dataclass(frozen=True)
class VolumeSpec:
    """A volume declared in a schema scope (``catalog.schema``, logical names)."""

    key: str
    schema: str
    name: str = ""
    volume_type: str = "MANAGED"
    managed: bool = True
    owner: str = ""
    comment: str = ""
    targets: tuple[str, ...] = ()


@dataclass(frozen=True)
class ClusterSpec:
    """A classic job cluster a job may select by name; serverless stays the default.

    Size is ``num_workers``, an autoscale range (``min_workers`` with ``max_workers``) or the ``single_node`` preset.
    ``spot_executors`` names the cloud (``aws``, ``azure`` or ``gcp``) whose executors run on spot capacity with an
    on-demand fallback while the driver stays on demand; empty keeps every node on the cloud's default.
    """

    key: str
    spark_version: str
    node_type_id: str
    num_workers: int = 1
    min_workers: int = 0
    max_workers: int = 0
    single_node: bool = False
    data_security_mode: str = "SINGLE_USER"
    policy_id: str = ""
    spark_conf: Mapping[str, str] = field(default_factory=dict)
    custom_tags: Mapping[str, str] = field(default_factory=dict)
    spot_executors: str = ""


@dataclass(frozen=True)
class JobSpec:
    """A job: which graph tasks it runs and how it is scheduled, notified and limited.

    ``contracts`` maps a producer task id outside this job to how its readiness is guaranteed:
    ``run_job:<job>`` (this job starts the producer's job first), ``trigger`` (this job's table
    trigger fires on the producer's output) or ``external`` (an acknowledged, validated input).
    """

    key: str
    select: tuple[str, ...]
    name: str = ""
    exclude: tuple[str, ...] = ()
    contracts: Mapping[str, str] = field(default_factory=dict)
    schedule: str = ""
    timezone: str = "UTC"
    paused: bool = False
    trigger_tables: tuple[str, ...] = ()
    trigger_condition: str = "ANY_UPDATED"
    trigger_min_seconds: int = 0
    trigger_wait_seconds: int = 0
    notify_start: tuple[str, ...] = ()
    notify_success: tuple[str, ...] = ()
    notify_failure: tuple[str, ...] = ()
    run_as_user: str = ""
    run_as_service_principal: str = ""
    max_concurrent_runs: int = 1
    timeout_seconds: int = 0
    max_retries: int = 0
    parameters: Mapping[str, str | int | float | bool | None] = field(default_factory=dict)
    tags: Mapping[str, str] = field(default_factory=dict)
    targets: tuple[str, ...] = ()
    environment: str = ""
    cluster: str = ""
    budget_policy: str = ""


@dataclass(frozen=True)
class UnitSpec:
    """A deployment unit: a bundle root with its own state, owning the tasks ``select`` picks.

    ``root`` is the unit's bundle root relative to the project root. ``owns`` maps a resource
    address (``jobs.nightly``) to the justification of an ownership override.
    """

    name: str
    root: str
    select: tuple[str, ...]
    owns: Mapping[str, str] = field(default_factory=dict)
    version: str = ""


@dataclass(frozen=True)
class GenieWarehouseSpec:
    """What every warehouse a declared Genie space runs on must carry (``[bundle.genie_warehouses]``).

    ``tags`` are custom tags the warehouse must hold with these values; ``budget_policy`` the policy id it must use.
    """

    tags: Mapping[str, str] = field(default_factory=dict)
    budget_policy: str = ""


@dataclass(frozen=True)
class ArtifactSpec:
    """The project's versioned code artifact: the package carrying the project and where each version is published.

    ``source`` holds ``{version}``, replaced by the version a unit pins: a wheel path or a pip requirement.
    """

    package: str
    source: str

    def reference(self, version: str) -> str:
        """Return the dependency of ``version``."""
        return self.source.replace(VERSION_PLACEHOLDER, version)


@dataclass(frozen=True)
class BundleSettings:
    """Everything the bundle layer reads from the project file."""

    wheel: str = ""
    environment_version: str = DEFAULT_ENVIRONMENT_VERSION
    compute: str = COMPUTE_SERVERLESS
    manage_catalogs: bool = False
    manage_schemas: bool = True
    catalogs: Mapping[str, ScopeOptions] = field(default_factory=dict)
    schemas: Mapping[str, ScopeOptions] = field(default_factory=dict)
    volumes: tuple[VolumeSpec, ...] = ()
    clusters: Mapping[str, ClusterSpec] = field(default_factory=dict)
    jobs: tuple[JobSpec, ...] = ()
    preserved: tuple[str, ...] = ()
    genie_spaces: tuple[str, ...] = ()
    genie_warehouses: GenieWarehouseSpec | None = None
    units: tuple[UnitSpec, ...] = ()
    artifact: ArtifactSpec | None = None
    paths: Mapping[str, str] = field(default_factory=dict)
    adopt: Mapping[str, str] = field(default_factory=dict)


def _fail(where: str, message: str) -> ConfigError:
    return ConfigError(f"{PROJECT_FILE}: {where}: {message}")


def _table(value: object, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _fail(where, "must be a table")
    return cast("dict[str, Any]", value)


def _check_keys(table: Mapping[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise _fail(where, f"unknown key(s) {', '.join(unknown)}")


def _text(table: Mapping[str, Any], key: str, where: str, default: str = "") -> str:
    value = table.get(key, default)
    if not isinstance(value, str):
        raise _fail(where, f"{key} must be a string")
    return value


def _flag(table: Mapping[str, Any], key: str, where: str, *, default: bool) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise _fail(where, f"{key} must be true or false")
    return value


def _count(table: Mapping[str, Any], key: str, where: str, default: int = 0) -> int:
    value = table.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise _fail(where, f"{key} must be a non-negative integer")
    return value


def _list(table: Mapping[str, Any], key: str, where: str) -> tuple[str, ...]:
    value = table.get(key, [])
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise _fail(where, f"{key} must be a list of non-empty strings")
    return tuple(value)


def _strings(table: Mapping[str, Any], key: str, where: str) -> dict[str, str]:
    value = _table(table.get(key, {}), f"{where}.{key}")
    if not all(isinstance(item, str) for item in value.values()):
        raise _fail(where, f"{key} values must be strings")
    return dict(sorted(value.items()))


_SCOPE_KEYS = {"managed", "owner", "comment", "targets"}


def _scope(raw: object, where: str) -> ScopeOptions:
    table = _table(raw, where)
    _check_keys(table, _SCOPE_KEYS, where)
    managed = table.get("managed")
    if managed is not None and not isinstance(managed, bool):
        raise _fail(where, "managed must be true or false")
    return ScopeOptions(
        managed, _text(table, "owner", where), _text(table, "comment", where), _list(table, "targets", where)
    )


def _volume(key: str, raw: object) -> VolumeSpec:
    where = f"[bundle.volumes.{key}]"
    table = _table(raw, where)
    _check_keys(table, _SCOPE_KEYS | {"schema", "name", "volume_type"}, where)
    if not _text(table, "schema", where):
        raise _fail(where, "schema (logical catalog.schema) is required")
    return VolumeSpec(
        key=key,
        schema=_text(table, "schema", where),
        name=_text(table, "name", where),
        volume_type=_text(table, "volume_type", where, "MANAGED"),
        managed=_flag(table, "managed", where, default=True),
        owner=_text(table, "owner", where),
        comment=_text(table, "comment", where),
        targets=_list(table, "targets", where),
    )


_JOB_KEYS = {"name", "select", "exclude", "contracts", "schedule", "timezone", "paused", "trigger_tables"}
_JOB_KEYS |= {"trigger_condition", "trigger_min_seconds", "trigger_wait_seconds", "notify_start", "notify_success"}
_JOB_KEYS |= {"notify_failure", "run_as_user", "run_as_service_principal", "max_concurrent_runs", "timeout_seconds"}
_JOB_KEYS |= {"max_retries", "parameters", "tags", "targets", "environment", "cluster", "budget_policy"}


def _job(key: str, raw: object) -> JobSpec:
    where = f"[jobs.{key}]"
    table = _table(raw, where)
    if "steps" in table:
        raise _fail(where, "steps are workflow task classes now (Notebook, Condition, RunJob, ...); select them")
    _check_keys(table, _JOB_KEYS, where)
    parameters = _table(table.get("parameters", {}), f"{where}.parameters")
    return JobSpec(
        key=key,
        name=_text(table, "name", where),
        select=_list(table, "select", where),
        exclude=_list(table, "exclude", where),
        contracts=_strings(table, "contracts", where),
        schedule=_text(table, "schedule", where),
        timezone=_text(table, "timezone", where, "UTC"),
        paused=_flag(table, "paused", where, default=False),
        trigger_tables=_list(table, "trigger_tables", where),
        trigger_condition=_text(table, "trigger_condition", where, "ANY_UPDATED"),
        trigger_min_seconds=_count(table, "trigger_min_seconds", where),
        trigger_wait_seconds=_count(table, "trigger_wait_seconds", where),
        notify_start=_list(table, "notify_start", where),
        notify_success=_list(table, "notify_success", where),
        notify_failure=_list(table, "notify_failure", where),
        run_as_user=_text(table, "run_as_user", where),
        run_as_service_principal=_text(table, "run_as_service_principal", where),
        max_concurrent_runs=_count(table, "max_concurrent_runs", where, 1),
        timeout_seconds=_count(table, "timeout_seconds", where),
        max_retries=_count(table, "max_retries", where),
        parameters=parameters,
        tags=_strings(table, "tags", where),
        targets=_list(table, "targets", where),
        environment=_text(table, "environment", where),
        cluster=_text(table, "cluster", where),
        budget_policy=_text(table, "budget_policy", where),
    )


_CLUSTER_KEYS = {"spark_version", "node_type_id", "num_workers", "min_workers", "max_workers", "single_node"}
_CLUSTER_KEYS |= {"data_security_mode", "policy_id", "spark_conf", "custom_tags", "spot_executors"}
#: The clouds ``spot_executors`` accepts.
SPOT_CLOUDS = ("aws", "azure", "gcp")
_SIZE_KEYS = ("num_workers", "min_workers", "max_workers")


def _cluster(key: str, raw: object) -> ClusterSpec:
    where = f"[bundle.clusters.{key}]"
    table = _table(raw, where)
    _check_keys(table, _CLUSTER_KEYS, where)
    for required in ("spark_version", "node_type_id"):
        if not _text(table, required, where):
            raise _fail(where, f"{required} is required")
    single = _flag(table, "single_node", where, default=False)
    autoscale = "min_workers" in table or "max_workers" in table
    sized = [name for name in _SIZE_KEYS if name in table]
    if single and sized:
        raise _fail(where, f"single_node excludes {', '.join(sized)}")
    if autoscale and "num_workers" in table:
        raise _fail(where, "num_workers and an autoscale range (min_workers, max_workers) are exclusive")
    spot = _text(table, "spot_executors", where)
    if spot and spot not in SPOT_CLOUDS:
        raise _fail(where, f"spot_executors must be one of {', '.join(SPOT_CLOUDS)}, got {spot!r}")
    if spot and single:
        raise _fail(where, "spot_executors needs executors; a single_node cluster has none")
    minimum, maximum = _count(table, "min_workers", where), _count(table, "max_workers", where)
    if autoscale and not 1 <= minimum <= maximum:
        raise _fail(where, "autoscale needs min_workers and max_workers with 1 <= min_workers <= max_workers")
    return ClusterSpec(
        key=key,
        spark_version=_text(table, "spark_version", where),
        node_type_id=_text(table, "node_type_id", where),
        num_workers=_count(table, "num_workers", where, 1),
        min_workers=minimum,
        max_workers=maximum,
        single_node=single,
        data_security_mode=_text(table, "data_security_mode", where, "SINGLE_USER"),
        policy_id=_text(table, "policy_id", where),
        spark_conf=_strings(table, "spark_conf", where),
        custom_tags=_strings(table, "custom_tags", where),
        spot_executors=spot,
    )


_UNIT_KEYS = {"root", "select", "owns", "version"}
#: A resource address: ``<type>.<key>``, the ``preserved`` grammar and a plan key without ``resources.``.
ADDRESS = re.compile(r"[a-z_]+\.[A-Za-z0-9_]+")


def _unit_root(name: str, table: Mapping[str, Any], where: str) -> str:
    raw = _text(table, "root", where, f"units/{name}")
    path = PurePosixPath(raw)
    if not raw or path.is_absolute() or ".." in path.parts or str(path) == ".":
        raise _fail(where, "root must be a relative directory inside the project, not the project root")
    return str(path)


def _unit(name: str, raw: object) -> UnitSpec:
    where = f"[units.{name}]"
    table = _table(raw, where)
    _check_keys(table, _UNIT_KEYS, where)
    select = _list(table, "select", where)
    if not select:
        raise _fail(where, "select (task ids or patterns) is required")
    owns = _strings(table, "owns", where)
    for address, reason in owns.items():
        if not ADDRESS.fullmatch(address):
            raise _fail(where, f"owns key {address!r} must be a resource address like 'jobs.nightly'")
        if not reason.strip():
            raise _fail(where, f"owns {address!r} needs a justification")
    version = _text(table, "version", where)
    if version and not VERSION.fullmatch(version):
        raise _fail(where, f"version {version!r} must start with a digit and hold no spaces")
    return UnitSpec(name=name, root=_unit_root(name, table, where), select=select, owns=owns, version=version)


def _units(data: Mapping[str, Any]) -> tuple[UnitSpec, ...]:
    units: list[UnitSpec] = []
    roots: dict[str, str] = {}
    for name, raw in sorted(_table(data.get("units", {}), "[units]").items()):
        if not NAME.fullmatch(name):
            where = "[units]"
            raise _fail(where, f"unit name {name!r} must match {NAME.pattern}")
        unit = _unit(name, raw)
        if unit.root in roots:
            where = f"[units.{name}]"
            raise _fail(where, f"root {unit.root!r} is already the root of unit {roots[unit.root]!r}")
        roots[unit.root] = name
        units.append(unit)
    return tuple(units)


_BUNDLE_KEYS = {"wheel", "environment_version", "compute", "manage_catalogs", "manage_schemas", "catalogs", "schemas"}
_BUNDLE_KEYS |= {"volumes", "preserved", "genie_spaces", "genie_warehouses", "clusters", "artifact"}
_ARTIFACT_KEYS = {"package", "source"}
_GENIE_WAREHOUSE_KEYS = {"tags", "budget_policy"}


def _genie_warehouses(bundle: Mapping[str, Any]) -> GenieWarehouseSpec | None:
    """Read ``[bundle.genie_warehouses]``: the tags and budget policy Genie warehouses must carry."""
    if "genie_warehouses" not in bundle:
        return None
    where = "[bundle.genie_warehouses]"
    table = _table(bundle["genie_warehouses"], where)
    _check_keys(table, _GENIE_WAREHOUSE_KEYS, where)
    spec = GenieWarehouseSpec(tags=_strings(table, "tags", where), budget_policy=_text(table, "budget_policy", where))
    if not spec.tags and not spec.budget_policy:
        raise _fail(where, "declare tags, budget_policy or both")
    return spec


def _artifact(bundle: Mapping[str, Any], units: tuple[UnitSpec, ...]) -> ArtifactSpec | None:
    """Read ``[bundle.artifact]``; it needs units, and a unit's ``version`` needs it."""
    where = "[bundle.artifact]"
    if "artifact" not in bundle:
        pinned = next((unit.name for unit in units if unit.version), None)
        if pinned is not None:
            where = f"[units.{pinned}]"
            raise _fail(where, "version pins the code artifact; declare [bundle.artifact]")
        return None
    table = _table(bundle["artifact"], where)
    _check_keys(table, _ARTIFACT_KEYS, where)
    package, source = _text(table, "package", where), _text(table, "source", where)
    if not PACKAGE.fullmatch(package):
        raise _fail(where, "package must name the import package that carries bricksmith.toml")
    if VERSION_PLACEHOLDER not in source:
        raise _fail(where, f"source must hold {VERSION_PLACEHOLDER}, replaced by the version each unit pins")
    if not units:
        raise _fail(where, "the code artifact is pinned per deployment unit; declare [units]")
    return ArtifactSpec(package, source)


#: The resource kinds whose folder is part of their identity: a different folder recreates them.
IMMUTABLE_KINDS = ("dashboards", "genie_spaces")
_UNSTABLE = ("${bundle.", "${workspace.")


def unstable_reference(path: str) -> bool:
    """Whether ``path`` reads a bundle or workspace root, which follows the bundle (and so the unit)."""
    return any(marker in path for marker in _UNSTABLE)


def _paths(data: Mapping[str, Any]) -> dict[str, str]:
    """Read ``[paths]``: the literal folder of each immutable-identity resource, by address."""
    where = "[paths]"
    found = _strings(data, "paths", "bricksmith.toml")
    for address, path in found.items():
        kind, _, key = address.partition(".")
        if kind not in IMMUTABLE_KINDS or not NAME.fullmatch(key):
            raise _fail(where, f"{address!r} must be 'genie_spaces.<key>' or 'dashboards.<key>'")
        if not path.startswith("/"):
            raise _fail(where, f"{address!r}: the folder must be an absolute workspace path")
        if unstable_reference(path):
            raise _fail(where, f"{address!r}: the folder must be literal, not derived from the bundle or its root")
    return found


def _adopt(data: Mapping[str, Any]) -> dict[str, str]:
    """Read ``[adopt]``: the remote id to bind to a Genie space, by address."""
    where = "[adopt]"
    found = _strings(data, "adopt", "bricksmith.toml")
    for address, remote in found.items():
        kind, _, key = address.partition(".")
        if kind != "genie_spaces" or not NAME.fullmatch(key):
            raise _fail(where, f"{address!r} must be 'genie_spaces.<key>'")
        if not remote.strip():
            raise _fail(where, f"{address!r} needs the remote id")
    return found


def parse_settings(data: Mapping[str, Any]) -> BundleSettings:
    """Build settings from ``[bundle]``, ``[jobs]`` and ``[units]``; raise :class:`ConfigError` on a malformed entry."""
    bundle = _table(data.get("bundle", {}), "[bundle]")
    _check_keys(bundle, _BUNDLE_KEYS, "[bundle]")
    jobs = _table(data.get("jobs", {}), "[jobs]")
    for key in jobs:
        if not NAME.fullmatch(key):
            where = "[jobs]"
            raise _fail(where, f"job key {key!r} must match {NAME.pattern}")
    for key in (*_table(bundle.get("volumes", {}), "[bundle.volumes]"),):
        if not NAME.fullmatch(key):
            where = "[bundle.volumes]"
            raise _fail(where, f"volume key {key!r} must match {NAME.pattern}")
    clusters = _table(bundle.get("clusters", {}), "[bundle.clusters]")
    for key in clusters:
        if not NAME.fullmatch(key):
            where = "[bundle.clusters]"
            raise _fail(where, f"cluster key {key!r} must match {NAME.pattern}")
    units = _units(data)
    return BundleSettings(
        wheel=_text(bundle, "wheel", "[bundle]"),
        environment_version=_text(bundle, "environment_version", "[bundle]", DEFAULT_ENVIRONMENT_VERSION),
        compute=_text(bundle, "compute", "[bundle]", COMPUTE_SERVERLESS),
        manage_catalogs=_flag(bundle, "manage_catalogs", "[bundle]", default=False),
        manage_schemas=_flag(bundle, "manage_schemas", "[bundle]", default=True),
        catalogs={
            key: _scope(raw, f"[bundle.catalogs.{key}]")
            for key, raw in sorted(_table(bundle.get("catalogs", {}), "[bundle.catalogs]").items())
        },
        schemas={
            key: _scope(raw, f"[bundle.schemas.{key}]")
            for key, raw in sorted(_table(bundle.get("schemas", {}), "[bundle.schemas]").items())
        },
        volumes=tuple(
            _volume(key, raw) for key, raw in sorted(_table(bundle.get("volumes", {}), "[bundle.volumes]").items())
        ),
        clusters={key: _cluster(key, raw) for key, raw in sorted(clusters.items())},
        jobs=tuple(_job(key, raw) for key, raw in sorted(jobs.items())),
        preserved=_list(bundle, "preserved", "[bundle]"),
        genie_spaces=_list(bundle, "genie_spaces", "[bundle]"),
        genie_warehouses=_genie_warehouses(bundle),
        units=units,
        artifact=_artifact(bundle, units),
        paths=_paths(data),
        adopt=_adopt(data),
    )


def load_settings(root: Path | str = ".") -> BundleSettings:
    """Read the bundle, job and unit tables of ``bricksmith.toml`` under ``root`` (defaults when absent)."""
    path = Path(root) / PROJECT_FILE
    if not path.is_file():
        return BundleSettings()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        message = f"{PROJECT_FILE}: {error}"
        raise ConfigError(message) from error
    return parse_settings(data)


def checked_parameters(job: JobSpec) -> dict[str, str]:
    """Return the job parameters validated as scalars and rendered as text (job parameters are strings)."""
    values = validate_parameters(dict(job.parameters))
    return {
        key: ("" if value is None else str(value).lower() if isinstance(value, bool) else str(value))
        for key, value in values.items()
    }

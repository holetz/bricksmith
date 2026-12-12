"""The project cost table base: billed usage with its attribution to the project's resources.

The kinds are ``usage_daily`` (the workspace's daily billed usage at list price, each row attributed to a declared
resource or ``unattributed``) and ``wasted`` (the cost of failed job runs).

Standard library only. ``class ProjectCosts(CostUsageTable): cost_usage = "usage_daily"`` declares a merge table whose
schema, keys and primary key come from the kind; the ``cost_*`` attributes travel as ``options["cost_usage"]``. The rows
are collected by :mod:`bricksmith.costs.collect`, imported only when the task builds.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, ClassVar, cast

from bricksmith.errors import ValidationError
from bricksmith.tasks.tables import MergeTable

if TYPE_CHECKING:
    from bricksmith.runner.context import TaskContext
    from bricksmith.tasks.declaration import TaskDeclaration

#: The column types of each cost kind, in table order.
SCHEMAS: dict[str, dict[str, str]] = {
    "usage_daily": {
        "usage_date": "date",
        "workspace_id": "string",
        "cloud": "string",
        "sku_name": "string",
        "billing_origin_product": "string",
        "usage_unit": "string",
        "resource_kind": "string",
        "resource_id": "string",
        "run_as": "string",
        "quantity": "double",
        "list_cost": "double",
        "currency": "string",
        "priced": "boolean",
        "unpriced_quantity": "double",
        "effective_cost": "double",
        "attribution": "string",
        "collected_at": "timestamp",
    },
    "wasted": {
        "usage_date": "date",
        "job_id": "string",
        "run_id": "string",
        "result_state": "string",
        "dbus": "double",
        "list_cost": "double",
        "currency": "string",
        "collected_at": "timestamp",
    },
}
#: The merge keys of each kind.
KEYS: dict[str, tuple[str, ...]] = {
    "usage_daily": (
        "usage_date",
        "workspace_id",
        "sku_name",
        "usage_unit",
        "resource_kind",
        "resource_id",
        "attribution",
    ),
    "wasted": ("usage_date", "job_id", "run_id"),
}
#: The option key the ``cost_*`` attributes travel under.
OPTION_KEY = "cost_usage"
DEFAULT_DAYS = 35
#: The attributes the base fixes from the kind; a subclass may not declare them.
_DERIVED = ("schema", "keys", "primary_key")
_COST_FIELDS = ("cost_usage", "cost_days", "cost_tag_keys", "cost_jobs", "cost_warehouses")
_TAG = re.compile(r"^[A-Za-z_][A-Za-z0-9_.:-]*$")
_ID = re.compile(r"^[A-Za-z0-9_-]+$")


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class CostSources:
    """Where the rows come from: a SQL runner returning row mappings, and the clock."""

    sql: Callable[[str], Sequence[Mapping[str, Any]]] | None = None
    now: Callable[[], datetime] = field(default=_now)


def _names(value: object, what: str, pattern: re.Pattern[str]) -> list[str]:
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list | tuple) or not all(isinstance(item, str) and item for item in items):
        msg = f"{what} must be a list of non-empty strings, got {value!r}"
        raise ValidationError(msg)
    bad = [item for item in items if not pattern.match(item)]
    if bad:
        msg = f"{what} has malformed entries {bad}"
        raise ValidationError(msg)
    return list(items)


def _resources(value: object, what: str) -> dict[str, str]:
    """Validate a ``{declared key: platform id}`` mapping and return it as ``{platform id: declared key}``."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        msg = f"{what} must map a declared key to a platform id, got {value!r}"
        raise ValidationError(msg)
    inverted: dict[str, str] = {}
    for key, identifier in value.items():
        if not isinstance(key, str) or not key or not isinstance(identifier, str) or not _ID.match(identifier):
            msg = f"{what} has a malformed entry {key!r}: {identifier!r}"
            raise ValidationError(msg)
        inverted[identifier] = key
    return inverted


def cost_options(values: Mapping[str, object]) -> dict[str, object]:
    """Validate the ``cost_*`` attribute values and return them as the ``cost_usage`` option."""
    kind = values.get("cost_usage")
    if kind not in SCHEMAS:
        msg = f"cost_usage must be one of {', '.join(SCHEMAS)}, got {kind!r}"
        raise ValidationError(msg)
    days = values.get("cost_days")
    if days is not None and (isinstance(days, bool) or not isinstance(days, int) or days < 1):
        msg = f"cost_days must be a positive integer, got {days!r}"
        raise ValidationError(msg)
    return {
        "kind": kind,
        "days": DEFAULT_DAYS if days is None else days,
        "tag_keys": _names(values.get("cost_tag_keys") or [], "cost_tag_keys", _TAG),
        "resources": {
            "jobs": _resources(values.get("cost_jobs"), "cost_jobs"),
            "warehouses": _resources(values.get("cost_warehouses"), "cost_warehouses"),
        },
    }


class CostUsageTable(MergeTable, builtin=True):
    """A project cost table: ``cost_usage`` picks the kind (one of :data:`SCHEMAS`).

    The kind fixes ``schema``, ``keys`` and ``primary_key``. ``cost_days`` is the window re-read on every run (default
    35, so late-arriving billing rows are merged). ``cost_jobs`` and ``cost_warehouses`` map a declared key to the
    platform id of a job or SQL warehouse of the project; ``cost_tag_keys`` lists the usage tags that attribute a row
    the declared resources do not. A row matching none is ``unattributed``. Money is list price.
    """

    declaration_fields = (*MergeTable.declaration_fields, *_COST_FIELDS)
    on_empty: ClassVar[str] = "allow_empty"
    cost_usage: ClassVar[str | None] = None
    cost_days: ClassVar[int | None] = None
    cost_tag_keys: ClassVar[Sequence[str]] = ()
    cost_jobs: ClassVar[Mapping[str, str] | None] = None
    cost_warehouses: ClassVar[Mapping[str, str] | None] = None

    @classmethod
    def declare(cls, default_name: str, values: Mapping[str, object]) -> TaskDeclaration:
        """Validate the cost attributes, derive the table attributes of the kind and declare the merge table."""
        subject = str(values.get("name") or default_name)
        declared = sorted(item for item in _DERIVED if values.get(item) not in (None, (), [], {}))
        if declared:
            msg = f"{subject}: a cost usage table derives {declared} from cost_usage; do not declare them"
            raise ValidationError(msg)
        try:
            options = cost_options(values)
        except ValidationError as error:
            msg = f"{subject}: {error.message}"
            raise ValidationError(msg) from error
        kind = str(options["kind"])
        merged = {k: v for k, v in values.items() if k not in _COST_FIELDS}
        merged.update(schema=dict(SCHEMAS[kind]), keys=list(KEYS[kind]), primary_key=list(KEYS[kind]))
        declaration = super().declare(default_name, merged)
        return replace(declaration, options={**declaration.options, OPTION_KEY: options})

    def cost_option(self) -> Mapping[str, Any]:
        """Return the validated ``cost_usage`` option of this task."""
        return cast("Mapping[str, Any]", self.declaration.options[OPTION_KEY])

    def usage_sources(self, ctx: TaskContext) -> CostSources:
        """Return the sources the rows come from: the run's Spark SQL; tests override this with fakes."""

        def sql(text: str) -> list[dict[str, Any]]:
            spark = getattr(ctx.io, "spark", None)
            if spark is None:
                msg = "the cost usage table needs a Spark session to read the system tables"
                raise ValidationError(msg)
            return [row.asDict() for row in spark.sql(text).collect()]

        return CostSources(sql=sql)

    def build(self, ctx: TaskContext) -> object:
        """Collect the kind's rows from :meth:`usage_sources` and return them as a typed frame."""
        from bricksmith.costs.collect import collect  # noqa: PLC0415 - loaded where used

        sources = self.usage_sources(ctx)
        if not isinstance(sources, CostSources) or sources.sql is None:
            msg = "usage_sources must return CostSources with a SQL source"
            raise ValidationError(msg)
        option = self.cost_option()
        rows = collect(
            str(option["kind"]),
            sources.sql,
            days=int(option["days"]),
            resources=option["resources"],
            tag_keys=option["tag_keys"],
            collected_at=sources.now(),
        )
        spark = getattr(ctx.io, "spark", None)
        if spark is None:
            msg = "the cost usage table is written through a Spark session"
            raise ValidationError(msg)
        schema = SCHEMAS[str(option["kind"])]
        ddl = ", ".join(f"`{name}` {kind.upper()}" for name, kind in schema.items())
        return spark.createDataFrame([tuple(row.get(c) for c in schema) for row in rows], ddl)


__all__ = ["KEYS", "OPTION_KEY", "SCHEMAS", "CostSources", "CostUsageTable", "cost_options"]

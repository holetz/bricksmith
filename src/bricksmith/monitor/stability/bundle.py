"""The stability dashboard and SQL alerts as native bundle resources (decision 0002: Python resources, no YAML).

``databricks-bundles`` (the ``bundle`` extra) is imported inside the functions that need it. Reference
:func:`load_resources` from ``databricks.yml`` under ``python: resources:`` as
``bricksmith.monitor.stability.bundle:load_resources`` and declare the bundle variables ``dataset_catalog``,
``dataset_schema`` and ``warehouse_id`` per target, or call :func:`stability_dashboard` from a resource
function of your own to choose every value. SQL alerts are opt-in: reference :func:`load_alert_resources` or call
:func:`stability_alerts` with declared notification destinations.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, cast

from bricksmith.dashboards.bundle import dashboard_resources, require_bundles
from bricksmith.errors import ValidationError
from bricksmith.monitor.limits import RED
from bricksmith.monitor.persistence import CRITICAL, OPEN
from bricksmith.monitor.stability.dashboard import DISPLAY_NAME, dataset_names, declaration, source_name
from bricksmith.monitor.stability.engine import FAILED

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from databricks.bundles.core import Bundle, Resources  # pyright: ignore[reportMissingImports]

DEFAULT_KEY = "stability"
CATALOG_VARIABLE = "${var.dataset_catalog}"
SCHEMA_VARIABLE = "${var.dataset_schema}"
WAREHOUSE_VARIABLE = "${var.warehouse_id}"


def stability_dashboard(  # noqa: PLR0913 - one keyword per dashboard setting
    *,
    dataset_catalog: str,
    dataset_schema: str,
    warehouse_id: str = "",
    key: str = DEFAULT_KEY,
    display_name: str = DISPLAY_NAME,
    prefix: str = "stability_",
    parent_path: str = "",
    permissions: Sequence[Mapping[str, str]] = (),
) -> Resources:
    """Return the bundle resources holding the stability dashboard.

    ``dataset_catalog`` and ``dataset_schema`` locate the stability views and tables, and may be ``${var.*}``
    references so one definition deploys to every target. ``permissions`` are mappings such as
    ``{"level": "CAN_VIEW", "group_name": "analysts"}``.
    """
    if not dataset_catalog or not dataset_schema:
        msg = "the stability dashboard needs dataset_catalog and dataset_schema"
        raise ValidationError(msg)
    return dashboard_resources(
        declaration(),
        dataset_catalog=dataset_catalog,
        dataset_schema=dataset_schema,
        names={name: source_name(name, prefix, None) for name in dataset_names()},
        warehouse_id=warehouse_id,
        key=key,
        display_name=display_name,
        parent_path=parent_path,
        permissions=permissions,
    )


def load_resources(bundle: Bundle) -> Resources:  # noqa: ARG001 - the signature a bundle resource loader has
    """Return the stability dashboard parameterized by the bundle variables of the target.

    Reads ``dataset_catalog``, ``dataset_schema`` and ``warehouse_id`` as ``${var.*}`` references, so each target
    sets its own values in ``databricks.yml`` and the same definition deploys everywhere.
    """
    return stability_dashboard(
        dataset_catalog=CATALOG_VARIABLE, dataset_schema=SCHEMA_VARIABLE, warehouse_id=WAREHOUSE_VARIABLE
    )


#: Each alert condition: the view it reads, the ``WHERE`` clause it counts and a display title.
ALERT_CONDITIONS: dict[str, tuple[str, str, str]] = {
    "critical": ("open_alerts", f"effective_state = '{OPEN}' AND severity = '{CRITICAL}'", "critical open alerts"),
    "open": ("open_alerts", f"effective_state = '{OPEN}'", "open alerts"),
    "red": ("datasets", f"status = '{RED}'", "red datasets"),
    "failed": ("datasets", f"last_run_status = '{FAILED}'", "failed runs"),
}
DESTINATION_VARIABLE = "${var.alert_destination_id}"
_PREFIX = re.compile(r"^[A-Za-z0-9_]*$")


def _alert_query(catalog: str, schema: str, prefix: str, condition: str) -> str:
    view, where, _ = ALERT_CONDITIONS[condition]
    return f"SELECT count(*) AS {condition} FROM `{catalog}`.`{schema}`.`{prefix}{view}` WHERE {where}"  # noqa: S608


def _unique(values: Sequence[str], what: str) -> list[str]:
    for value in values:
        if not value or "://" in value:
            msg = f"alert {what} take ids or names, not empty values or URLs (a webhook URL is a secret): {value!r}"
            raise ValidationError(msg)
    return sorted(set(values))


def stability_alerts(  # noqa: PLR0913 - one keyword per alert setting
    *,
    dataset_catalog: str,
    dataset_schema: str,
    warehouse_id: str,
    destinations: Sequence[str] = (),
    users: Sequence[str] = (),
    conditions: Sequence[str] = ("critical",),
    prefix: str = "stability_",
    key_prefix: str = "stability_",
    schedule: str = "0 0 7 * * ?",
    timezone: str = "UTC",
    parent_path: str = "",
    permissions: Sequence[Mapping[str, str]] = (),
    notify_on_ok: bool = False,
) -> Resources:
    """Return bundle resources holding one SQL alert per stability condition in ``conditions``.

    Each alert counts the rows of a stability view that meet its condition (see :data:`ALERT_CONDITIONS`) on the
    quartz ``schedule`` and triggers when the count is above zero. Notifications go to ``destinations``
    (notification destination ids) and ``users`` (workspace user names); at least one is required, and neither ever
    holds a secret. ``dataset_catalog``, ``dataset_schema``, ``warehouse_id`` and the destinations may be ``${var.*}``
    references. The resource keys are ``<key_prefix><condition>``; the output does not depend on the order of the
    inputs.
    """
    require_bundles()
    from databricks.bundles.alerts import Alert  # noqa: PLC0415  # pyright: ignore[reportMissingImports]
    from databricks.bundles.core import Resources  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    for name, value in (("dataset_catalog", dataset_catalog), ("dataset_schema", dataset_schema)):
        if not value or "`" in value:
            msg = f"stability alerts need a {name} without backticks, got {value!r}"
            raise ValidationError(msg)
    if not warehouse_id:
        msg = "stability alerts need a warehouse_id"
        raise ValidationError(msg)
    if not _PREFIX.match(prefix):
        msg = f"the view prefix must hold only letters, digits and underscores: {prefix!r}"
        raise ValidationError(msg)
    unknown = sorted(set(conditions) - set(ALERT_CONDITIONS))
    if unknown or not conditions:
        msg = f"unknown or missing alert conditions {unknown}; choose from {list(ALERT_CONDITIONS)}"
        raise ValidationError(msg)
    subscriptions = [{"destination_id": d} for d in _unique(destinations, "destinations")]
    subscriptions += [{"user_email": u} for u in _unique(users, "users")]
    if not subscriptions:
        msg = "stability alerts are opt-in: declare at least one notification destination id or user name"
        raise ValidationError(msg)
    resources = Resources()
    for condition in (c for c in ALERT_CONDITIONS if c in conditions):
        data: dict[str, Any] = {
            "display_name": f"Data stability: {ALERT_CONDITIONS[condition][2]}",
            "query_text": _alert_query(dataset_catalog, dataset_schema, prefix, condition),
            "warehouse_id": warehouse_id,
            "schedule": {"quartz_cron_schedule": schedule, "timezone_id": timezone},
            "evaluation": {
                "source": {"name": condition},
                "comparison_operator": "GREATER_THAN",
                "threshold": {"value": {"double_value": 0.0}},
                "empty_result_state": "OK",
                "notification": {"notify_on_ok": notify_on_ok, "subscriptions": subscriptions},
            },
            "permissions": [dict(p) for p in permissions],
        }
        if parent_path:
            data["parent_path"] = parent_path
        resources.add_alert(f"{key_prefix}{condition}", Alert.from_dict(cast("Any", data)))
    return resources


def load_alert_resources(bundle: Bundle) -> Resources:  # noqa: ARG001 - the signature a bundle resource loader has
    """Return the ``critical`` stability alert parameterized by the bundle variables of the target.

    Reads ``dataset_catalog``, ``dataset_schema``, ``warehouse_id`` and ``alert_destination_id`` as ``${var.*}``
    references; listing this loader in ``databricks.yml`` is the opt-in.
    """
    return stability_alerts(
        dataset_catalog=CATALOG_VARIABLE,
        dataset_schema=SCHEMA_VARIABLE,
        warehouse_id=WAREHOUSE_VARIABLE,
        destinations=[DESTINATION_VARIABLE],
    )


__all__ = ["ALERT_CONDITIONS", "load_alert_resources", "load_resources", "stability_alerts", "stability_dashboard"]

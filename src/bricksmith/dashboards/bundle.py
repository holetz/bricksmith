"""A declared dashboard as a native bundle resource (decision 0002: Python resources, no generated YAML).

``databricks-bundles`` (the ``bundle`` extra) is imported inside the functions that need it, so importing this module
costs nothing. Call :func:`dashboard_resources` from a resource function referenced under ``python: resources:`` in
``databricks.yml``; ``dataset_catalog``, ``dataset_schema`` and ``warehouse_id`` may be ``${var.*}`` references, so one
declaration deploys to every target while ``names`` maps each logical table name to the target's physical name.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from bricksmith.dashboards.render import render, to_json
from bricksmith.errors import MissingExtraError, ValidationError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from databricks.bundles.core import Resources  # pyright: ignore[reportMissingImports]

    from bricksmith.dashboards.model import Dashboard

DEFAULT_KEY = "dashboard"


def require_bundles() -> None:
    """Raise :class:`MissingExtraError` when ``databricks-bundles`` is not installed."""
    try:
        import databricks.bundles  # noqa: F401, PLC0415 - presence check only  # pyright: ignore[reportMissingImports]
    except ImportError as error:
        msg = "bundle resources need databricks-bundles; install it with: pip install 'bricksmith[bundle]'"
        raise MissingExtraError(msg) from error


def dashboard_resources(  # noqa: PLR0913 - one keyword per dashboard setting
    dashboard: Dashboard,
    *,
    dataset_catalog: str,
    dataset_schema: str,
    names: Mapping[str, str] | Callable[[str], str] | None = None,
    warehouse_id: str = "",
    key: str = DEFAULT_KEY,
    display_name: str = "",
    parent_path: str = "",
    permissions: Sequence[Mapping[str, str]] = (),
) -> Resources:
    """Return the bundle resources holding ``dashboard``, rendered and checked.

    The definition is rendered with ``names`` (see :func:`bricksmith.dashboards.render.render`), so a column a widget
    reads that its dataset lacks fails here, before any deploy. ``permissions`` are mappings such as
    ``{"level": "CAN_VIEW", "group_name": "analysts"}``; the resource key is the stable identity of the deployed
    dashboard.
    """
    require_bundles()
    from databricks.bundles.core import Resources  # noqa: PLC0415  # pyright: ignore[reportMissingImports]
    from databricks.bundles.dashboards import Dashboard as BundleDashboard  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    if not dataset_catalog or not dataset_schema:
        msg = "a dashboard needs dataset_catalog and dataset_schema"
        raise ValidationError(msg)
    title = display_name or dashboard.display_name
    if not title:
        msg = "a dashboard needs a display_name (on the declaration or as an argument)"
        raise ValidationError(msg)
    data: dict[str, Any] = {
        "display_name": title,
        "dataset_catalog": dataset_catalog,
        "dataset_schema": dataset_schema,
        "serialized_dashboard": to_json(render(dashboard, names)),
        "permissions": [dict(p) for p in permissions],
    }
    if warehouse_id:
        data["warehouse_id"] = warehouse_id
    if parent_path:
        data["parent_path"] = parent_path
    resources = Resources()
    resources.add_dashboard(key, BundleDashboard.from_dict(cast("Any", data)))
    return resources


__all__ = ["DEFAULT_KEY", "dashboard_resources", "require_bundles"]

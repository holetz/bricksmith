"""Resolve one declared dashboard per deploy target, so a development target renders its own dashboard.

A :class:`DashboardTarget` binds a target to the catalog, schema, warehouse and physical names it uses. A target that
is not ``production`` gets its own display name, so deploying it never replaces the production dashboard; the resource
key stays the stable identity. Nothing here talks to a workspace: :func:`resolve_target` is pure and
:func:`target_dashboard_resources` only builds the bundle resource (``databricks-bundles``, imported lazily by
:mod:`bricksmith.dashboards.bundle`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from bricksmith.dashboards.bundle import DEFAULT_KEY, dashboard_resources
from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from databricks.bundles.core import Resources  # pyright: ignore[reportMissingImports]

    from bricksmith.dashboards.model import Dashboard


@dataclass(frozen=True)
class DashboardTarget:
    """How one deploy target hosts the dashboard.

    ``catalog`` and ``schema`` qualify the dataset tables (``${var.*}`` references are fine); ``names`` maps logical
    names to the target's physical names. ``display_name`` overrides the default ``<title> (<target>)`` that a
    non-production target gets; a ``production`` target keeps the declared title.
    """

    catalog: str
    schema: str
    warehouse_id: str = ""
    names: Mapping[str, str] | Callable[[str], str] | None = None
    parent_path: str = ""
    permissions: tuple[Mapping[str, str], ...] = ()
    display_name: str = ""
    production: bool = False


def _binding(target: str, bindings: Mapping[str, DashboardTarget]) -> DashboardTarget:
    try:
        return bindings[target]
    except KeyError:
        known = ", ".join(sorted(bindings)) or "none"
        msg = f"no dashboard binding for the target `{target}`; declared targets: {known}"
        raise ValidationError(msg) from None


def resolve_target(
    dashboard: Dashboard, target: str, bindings: Mapping[str, DashboardTarget], *, display_name: str = ""
) -> dict[str, Any]:
    """Return the :func:`~bricksmith.dashboards.bundle.dashboard_resources` arguments for ``target``.

    An unknown target raises :class:`ValidationError` naming the declared ones.
    """
    binding = _binding(target, bindings)
    title = display_name or binding.display_name or dashboard.display_name
    if not title:
        msg = "a dashboard needs a display_name (on the declaration, the binding or as an argument)"
        raise ValidationError(msg)
    if not binding.production and not (display_name or binding.display_name):
        title = f"{title} ({target})"
    return {
        "dataset_catalog": binding.catalog,
        "dataset_schema": binding.schema,
        "names": binding.names,
        "warehouse_id": binding.warehouse_id,
        "display_name": title,
        "parent_path": binding.parent_path,
        "permissions": binding.permissions,
    }


def target_dashboard_resources(
    dashboard: Dashboard,
    target: str,
    bindings: Mapping[str, DashboardTarget],
    *,
    key: str = DEFAULT_KEY,
    permissions: Sequence[Mapping[str, str]] = (),
) -> Resources:
    """Return the bundle resources holding ``dashboard`` as ``target`` hosts it.

    ``permissions`` extend the binding's own. Nothing is deployed; run ``databricks bundle validate`` to preview.
    """
    arguments = resolve_target(dashboard, target, bindings)
    arguments["permissions"] = (*arguments["permissions"], *permissions)
    return dashboard_resources(dashboard, key=key, **arguments)


__all__ = ["DashboardTarget", "resolve_target", "target_dashboard_resources"]

"""A declared dashboard as a bundle resource."""

from __future__ import annotations

import json
from typing import Any

import pytest

from bricksmith.dashboards import Counter, Dashboard, Dataset, Page, Place, Table, render
from bricksmith.dashboards.bundle import dashboard_resources
from bricksmith.errors import ValidationError

pytest.importorskip("databricks.bundles")

NAMES = {"orders": "orders_v1"}


def _resource(resources: Any, key: str = "dashboard") -> Any:  # noqa: ANN401 - a native resource
    return resources.dashboards[key]


def _declared(column: str = "amount") -> Dashboard:
    dataset = Dataset("sales", "SELECT region, amount FROM {{orders}}")
    items = (
        Place(Counter("sales", column, "Total"), 0, 0, 3, 2),
        Place(Table("sales", ("region",), "Rows"), 0, 2, 6, 3),
    )
    return Dashboard((dataset,), (Page("main", "Main", items),), display_name="Sales")


def test_the_resource_carries_the_rendered_definition_and_scope() -> None:
    resources = dashboard_resources(
        _declared(),
        dataset_catalog="${var.dataset_catalog}",
        dataset_schema="s",
        names=NAMES,
        warehouse_id="w1",
        key="sales",
    )
    resource = _resource(resources, "sales")
    assert resource.display_name == "Sales"
    assert (str(resource.dataset_catalog), resource.dataset_schema, resource.warehouse_id) == (
        "${var.dataset_catalog}",
        "s",
        "w1",
    )
    assert json.loads(resource.serialized_dashboard) == render(_declared(), NAMES)


def test_the_serialized_body_is_byte_identical_between_builds() -> None:
    first = dashboard_resources(_declared(), dataset_catalog="c", dataset_schema="s", names=NAMES)
    second = dashboard_resources(_declared(), dataset_catalog="c", dataset_schema="s", names=NAMES)
    assert _resource(first).serialized_dashboard == _resource(second).serialized_dashboard


def test_a_widget_reading_a_missing_column_fails_before_any_resource_exists() -> None:
    with pytest.raises(ValidationError, match="does not select"):
        dashboard_resources(_declared("revenue"), dataset_catalog="c", dataset_schema="s", names=NAMES)


def test_settings_are_validated_and_location_and_permissions_pass_through() -> None:
    with pytest.raises(ValidationError, match="dataset_catalog"):
        dashboard_resources(_declared(), dataset_catalog="", dataset_schema="s", names=NAMES)
    unnamed = Dashboard(_declared().datasets, _declared().pages)
    with pytest.raises(ValidationError, match="display_name"):
        dashboard_resources(unnamed, dataset_catalog="c", dataset_schema="s", names=NAMES)
    resources = dashboard_resources(
        unnamed, dataset_catalog="c", dataset_schema="s", names=NAMES, display_name="Named", parent_path="/Shared/x",
        permissions=[{"level": "CAN_READ", "group_name": "analysts"}],
    )  # fmt: skip
    resource = _resource(resources)
    assert (resource.display_name, resource.parent_path, resource.permissions[0].group_name) == (
        "Named",
        "/Shared/x",
        "analysts",
    )


def test_two_dashboards_can_share_a_bundle_under_different_keys() -> None:
    resources = dashboard_resources(_declared(), dataset_catalog="c", dataset_schema="s", names=NAMES, key="a")
    resources.add_resources(
        dashboard_resources(_declared(), dataset_catalog="c", dataset_schema="s", names=NAMES, key="b")
    )
    assert set(resources.dashboards) == {"a", "b"}

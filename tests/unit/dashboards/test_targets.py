"""A declared dashboard resolves per deploy target."""

from __future__ import annotations

import json

import pytest

from bricksmith.dashboards import Counter, Dashboard, Dataset, Page, Place, render
from bricksmith.dashboards.targets import DashboardTarget, resolve_target, target_dashboard_resources
from bricksmith.errors import ValidationError

BINDINGS = {
    "dev": DashboardTarget("dev_cat", "dev_sch", names={"orders": "orders_dev"}, warehouse_id="w-dev"),
    "prod": DashboardTarget("prod_cat", "prod_sch", names={"orders": "orders"}, production=True),
}


def _declared() -> Dashboard:
    dataset = Dataset("sales", "SELECT amount FROM {{orders}}")
    page = Page("main", "Main", (Place(Counter("sales", "amount", "Total"), 0, 0, 3, 2),))
    return Dashboard((dataset,), (page,), display_name="Sales")


def test_a_development_target_gets_its_own_names_and_title() -> None:
    dev = resolve_target(_declared(), "dev", BINDINGS)
    assert dev["display_name"] == "Sales (dev)"
    assert (dev["dataset_catalog"], dev["dataset_schema"], dev["warehouse_id"]) == ("dev_cat", "dev_sch", "w-dev")
    assert "orders_dev" in json.dumps(render(_declared(), dev["names"]))


def test_production_keeps_the_declared_title() -> None:
    prod = resolve_target(_declared(), "prod", BINDINGS)
    assert prod["display_name"] == "Sales"
    assert "orders_dev" not in json.dumps(render(_declared(), prod["names"]))


def test_an_explicit_display_name_wins() -> None:
    bindings = {"dev": DashboardTarget("c", "s", display_name="Sales sandbox")}
    assert resolve_target(_declared(), "dev", bindings)["display_name"] == "Sales sandbox"


def test_an_unknown_target_names_the_declared_ones() -> None:
    with pytest.raises(ValidationError, match="declared targets: dev, prod"):
        resolve_target(_declared(), "staging", BINDINGS)


def test_a_missing_title_is_refused() -> None:
    bare = Dashboard(_declared().datasets, _declared().pages)
    with pytest.raises(ValidationError, match="display_name"):
        resolve_target(bare, "dev", BINDINGS)


def test_the_resource_is_built_for_the_target() -> None:
    pytest.importorskip("databricks.bundles")
    resources = target_dashboard_resources(_declared(), "dev", BINDINGS, key="sales")
    resource = resources.dashboards["sales"]
    assert resource.display_name == "Sales (dev)"
    assert json.loads(str(resource.serialized_dashboard)) == render(_declared(), {"orders": "orders_dev"})

"""The declared dashboard: placeholders, field checks, ids and layout at render time."""

from __future__ import annotations

import dataclasses
import json

import pytest

from bricksmith.dashboards import (
    Chart,
    Counter,
    Dashboard,
    Dataset,
    Filter,
    Page,
    Place,
    Table,
    Text,
    render,
    to_json,
)
from bricksmith.dashboards.render import placeholders, select_columns, widget_fields, widget_ids
from bricksmith.errors import ValidationError

SALES = Dataset("sales", "SELECT `region`, amount, o.day AS day FROM {{orders}}\nWHERE amount > 0")


def _dashboard(*items: Place, datasets: tuple[Dataset, ...] = (SALES,)) -> Dashboard:
    return Dashboard(datasets, (Page("main", "Main", items),))


def _full() -> Dashboard:
    return _dashboard(
        Place(Text(("Sales overview",)), 0, 0, 6, 1),
        Place(Filter("sales", "region"), 0, 1, 2, 1),
        Place(Counter("sales", "amount", "Total"), 2, 1, 2, 2),
        Place(Chart("sales", "day", ("amount",), "By day", kind="line", aggregate="SUM"), 0, 3, 6, 3),
        Place(Table("sales", ("region", "day", "amount"), "Rows"), 0, 6, 6, 4),
    )


def test_render_resolves_placeholders_per_target_and_is_deterministic() -> None:
    dev = render(_full(), {"orders": "dev_cat.sales.orders"})
    prod = render(_full(), lambda logical: f"prod_cat.sales.{logical}")
    assert "".join(dev["datasets"][0]["queryLines"]) == (
        "SELECT `region`, amount, o.day AS day FROM dev_cat.sales.orders\nWHERE amount > 0\n"
    )
    assert "FROM prod_cat.sales.orders\n" in "".join(prod["datasets"][0]["queryLines"])
    assert to_json(render(_full(), {"orders": "x"})) == to_json(render(_full(), {"orders": "x"}))
    assert dev == json.loads(json.dumps(dev))


def test_unmapped_placeholder_is_an_error_not_left_in_the_sql() -> None:
    with pytest.raises(ValidationError, match="logical name `orders`"):
        render(_full(), {"other": "t"})
    with pytest.raises(ValidationError, match="logical name `orders`"):
        render(_full())


def test_widget_reading_a_missing_column_fails_at_render() -> None:
    bad = _dashboard(Place(Table("sales", ("region", "revenue"), "Rows"), 0, 0, 6, 2))
    with pytest.raises(ValidationError, match="column `revenue`, which dataset `sales` does not select"):
        render(bad, {"orders": "t"})


@pytest.mark.parametrize(
    "widget",
    [
        Filter("sales", "nope"),
        Counter("sales", "nope", "x"),
        Chart("sales", "nope", ("amount",), "x"),
        Chart("sales", "day", ("nope",), "x"),
    ],
)
def test_every_widget_kind_is_checked_against_its_dataset(widget: Filter | Counter | Chart) -> None:
    with pytest.raises(ValidationError, match="does not select"):
        render(_dashboard(Place(widget, 0, 0, 2, 2)), {"orders": "t"})


def test_unknown_dataset_and_duplicates_fail() -> None:
    with pytest.raises(ValidationError, match="unknown dataset `ghost`"):
        render(_dashboard(Place(Filter("ghost", "region"), 0, 0, 2, 1)), {"orders": "t"})
    with pytest.raises(ValidationError, match="declared twice"):
        render(_dashboard(Place(Filter("sales", "region"), 0, 0, 2, 1), datasets=(SALES, SALES)), {"orders": "t"})
    page = Page("main", "Main", (Place(Filter("sales", "region"), 0, 0, 2, 1),))
    with pytest.raises(ValidationError, match="page ids repeat"):
        render(Dashboard((SALES,), (page, page)), {"orders": "t"})
    with pytest.raises(ValidationError, match="no pages"):
        render(Dashboard((SALES,), ()))


def test_layout_must_stay_on_the_grid_without_overlap() -> None:
    wide = _dashboard(Place(Filter("sales", "region"), 4, 0, 3, 1))
    with pytest.raises(ValidationError, match="leaves the 6-cell grid"):
        render(wide, {"orders": "t"})
    overlap = _dashboard(
        Place(Filter("sales", "region"), 0, 0, 3, 2), Place(Counter("sales", "amount", "T"), 2, 1, 2, 2)
    )
    with pytest.raises(ValidationError, match="overlaps"):
        render(overlap, {"orders": "t"})
    empty = _dashboard(Place(Filter("sales", "region"), 0, 0, 0, 1))
    with pytest.raises(ValidationError, match="empty size"):
        render(empty, {"orders": "t"})


def test_widget_ids_are_stable_unique_and_keep_explicit_names() -> None:
    dashboard = _dashboard(
        Place(Counter("sales", "amount", "Total"), 0, 0, 2, 1),
        Place(Counter("sales", "amount", "Total"), 2, 0, 2, 1),
        Place(Filter("sales", "region", name="pick_region"), 4, 0, 2, 1),
    )
    found = widget_ids(dashboard)
    ids = [found[key] for key in sorted(found)]
    assert ids == ["main_total", "main_total_2", "pick_region"]
    assert found == widget_ids(dashboard)
    clash = _dashboard(
        Place(Filter("sales", "region", name="a"), 0, 0, 2, 1), Place(Filter("sales", "region", name="a"), 2, 0, 2, 1)
    )
    with pytest.raises(ValidationError, match="used twice"):
        render(clash, {"orders": "t"})


def test_columns_are_inferred_from_a_simple_select_or_declared() -> None:
    assert select_columns("SELECT a, `b`, t.c, SUM(x) AS total, f(y, z) AS w FROM t") == ("a", "b", "c", "total", "w")
    with pytest.raises(ValidationError, match=r"declare Dataset\.columns"):
        select_columns("SELECT * FROM t")
    with pytest.raises(ValidationError, match="give it an alias"):
        select_columns("SELECT SUM(x) FROM t")
    star = Dataset("s", "SELECT * FROM {{t}}", columns=("a", "b"))
    ok = _dashboard(Place(Table("s", ("a",), "T"), 0, 0, 2, 1), datasets=(star,))
    assert render(ok, {"t": "x"})["datasets"][0]["queryLines"] == ["SELECT * FROM x\n"]


def test_placeholders_and_widget_fields_are_listed() -> None:
    assert placeholders("FROM {{a}} JOIN {{ b.c }} ON {{a}}") == ("a", "b.c")
    fields = widget_fields(_full())
    assert ("main", "sales", "amount") in fields
    assert all(dataset == "sales" for _, dataset, _ in fields)


def test_unknown_aggregate_and_chart_kind_fail() -> None:
    with pytest.raises(ValidationError, match="unknown aggregate"):
        render(_dashboard(Place(Counter("sales", "amount", "T", aggregate="MEDIAN"), 0, 0, 2, 1)), {"orders": "t"})  # type: ignore[arg-type]
    chart = Chart("sales", "day", ("amount",), "x", kind="pie")  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="unknown kind"):
        render(_dashboard(Place(chart, 0, 0, 2, 1)), {"orders": "t"})


def test_rendered_structure_has_pages_datasets_and_pinned_specs() -> None:
    definition = render(_full(), {"orders": "t"})
    assert set(definition) == {"datasets", "pages"}
    page = definition["pages"][0]
    assert page["pageType"] == "PAGE_TYPE_CANVAS"
    kinds = {i["widget"]["spec"]["widgetType"] for i in page["layout"] if "spec" in i["widget"]}
    assert kinds == {"filter-multi-select", "counter", "line", "table"}
    assert page["layout"][0]["widget"] == {
        "name": "main_sales_overview",
        "multilineTextboxSpec": {"lines": ["Sales overview"]},
    }
    assert dataclasses.is_dataclass(SALES)

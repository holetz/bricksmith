---
type: how-to
title: "Dashboards as code"
description: "How to declare an AI/BI dashboard in Python for any project, resolve its table names per deploy target, have widget fields checked against dataset columns at render, and ship it as a bundle resource."
resource: "src/bricksmith/dashboards/**"
timestamp: "2026-12-06T00:50:00-03:00"
audience: both
authority: current
---

# Dashboards as code

`bricksmith.dashboards` declares an AI/BI (Lakeview) dashboard in Python, so there is no `.lvdash.json` to maintain by
hand. A dashboard is datasets, widgets that read columns of those datasets, and pages that place the widgets on a grid.
The package uses the standard library only; the bundle resource imports `databricks-bundles` (the `bundle` extra) when
it is called. The stability dashboard (`bricksmith stability dashboard`) is declared on it too.

## Declare it

```python
from bricksmith.dashboards import Chart, Counter, Dashboard, Dataset, Filter, Page, Place, Table, Text

sales = Dataset("sales", "SELECT region, day, amount FROM {{orders}} WHERE amount > 0")

overview = Page(
    "overview",
    "Overview",
    (
        Place(Text(("Sales by region",)), 0, 0, 6, 1),
        Place(Filter("sales", "region"), 0, 1, 2, 1),
        Place(Counter("sales", "amount", "Total", aggregate="SUM"), 2, 1, 2, 2),
        Place(Chart("sales", "day", ("amount",), "By day", kind="line", aggregate="SUM"), 0, 3, 6, 4),
        Place(Table("sales", ("region", "day", "amount"), "Rows"), 0, 7, 6, 5),
    ),
)
DASHBOARD = Dashboard((sales,), (overview,), display_name="Sales")
```

- **Datasets.** `sql` is the query; `{{logical}}` placeholders stand for table or view names. `columns` lists what the
  query selects. When it is omitted the columns are inferred from a simple `SELECT a, b AS c FROM ...` list; a `*`, or
  an expression without an alias, needs the explicit `columns=(...)`.
- **Widgets.** `Filter`, `Counter` (an aggregate over a column), `Table`, `Chart` (`bar` or `line`, optionally
  aggregated) and `Text`. A widget reads a dataset by name.
- **Grid.** Six cells wide; `Place(widget, x, y, width, height)` sets the top-left cell and the size.
- **Ids.** A widget keeps its explicit `name`; otherwise its id is a slug of the page id and its title, with a numeric
  suffix on collision. Ids depend on declaration order only, so a deployed dashboard keeps its widgets across renders.

## Resolve names per target and render

```python
from bricksmith.dashboards import render, to_json

definition = render(DASHBOARD, {"orders": "main.sales.orders"})  # a mapping ...
definition = render(DASHBOARD, lambda logical: f"{CATALOG}.sales.{logical}")  # ... or a callable
text = to_json(definition)  # canonical, byte-identical between renders
```

An unmapped placeholder is an error; it is never left in the SQL. `render` fails with a `ValidationError` (exit code 4
on the command line) when:

- a widget reads a column its dataset does not select, or a dataset that is not declared;
- a placeholder has no physical name, a dataset or page id repeats, or two widgets share an id;
- a widget leaves the grid or overlaps another one, or a chart kind or aggregate is unknown.

## Ship it as a bundle resource

Call `dashboard_resources` from a resource function referenced under `python: resources:` in `databricks.yml`:

```python
from bricksmith.dashboards.bundle import dashboard_resources


def load_resources(bundle):
    return dashboard_resources(
        DASHBOARD,
        dataset_catalog="${var.dataset_catalog}",
        dataset_schema="${var.dataset_schema}",
        warehouse_id="${var.warehouse_id}",
        names={"orders": "orders"},
        key="sales",
    )
```

`dataset_catalog` and `dataset_schema` qualify the unqualified names, so the same declaration deploys to every target
with its own variables. `names` may instead map each logical name to a fully qualified physical name per target. The
render, and with it every field check, runs when the resources are built, before any deploy. The resource key (`key`) is
the stable identity of the deployed dashboard; `parent_path` and `permissions` pass through to the resource. Preview a
deploy with `databricks bundle validate` first; the bundle commands act on a workspace only when you run them.

## One dashboard per target

A dashboard need not exist only in production. Bind each deploy target with `DashboardTarget` and build the resource
for the target being deployed:

```python
from bricksmith.dashboards import DashboardTarget, target_dashboard_resources

BINDINGS = {
    "dev": DashboardTarget("dev_catalog", "sales", names={"orders": "orders_dev"}, warehouse_id="${var.warehouse_id}"),
    "prod": DashboardTarget("prod_catalog", "sales", names={"orders": "orders"}, production=True),
}


def load_resources(bundle):
    return target_dashboard_resources(DASHBOARD, bundle.target, BINDINGS, key="sales")
```

Each target renders the dashboard against its own tables, catalog, schema and warehouse. A target that is not
`production` gets its own display name (`<title> (<target>)`, or the binding's `display_name`), so a development deploy
never replaces the production dashboard; the resource `key` stays the stable identity. An unbound target fails with the
list of declared ones. Nothing is deployed by this code: preview with `databricks bundle validate`. When a view the
dashboard reads is renamed, [`schema guard --consumers`](schema-evolution.md#views-and-their-consumers) fails the change.

## The stability dashboard

`bricksmith.monitor.stability.dashboard.declaration()` returns the stability dashboard as a `Dashboard`, with one
placeholder per dataset; `dashboard_definition` renders it, and its output is pinned by golden files under
`tests/fixtures/dashboards/`. See [Data stability](stability.md) for its pages and its bundle resource.
The Lakeview widget spec versions the renderer emits are pinned in `bricksmith.dashboards.render.LVDASH_VERSION`; the
workspace validates the format on deploy.

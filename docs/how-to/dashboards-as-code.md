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

## Bound what a dashboard may read

`bricksmith consumption check` verifies, offline and read-only, that consumers read only the scopes the project
declares for them. Declare the boundary in `bricksmith.toml`:

```toml
[consumption]
dashboards = ["dashboards/sales.py"]   # module-level Dashboard values are checked
governance = "governance.toml"         # optional: grants used to check the readers

[consumption.dashboard]
scopes = ["serve.panels"]              # dotted prefixes a dashboard dataset may read
readers = ["analysts"]                 # logical principals that must hold read access

[consumption.genie_space]              # spaces listed in [bundle] genie_spaces
scopes = ["serve.panels"]

[consumption.semantic_model]
scopes = ["serve.panels"]

[[consumption.semantic_model.model]]
name = "sales"
tables = ["serve.panels.orders"]
```

A table is in scope when its name has exactly three parts (`catalog.schema.table`, identifier quotes removed) and its
leading parts equal every part of a scope of one, two or three parts; names compare case-insensitively. A name the
check cannot count is `not_verified`, never passed: two parts (they resolve against a session catalog the check cannot
know offline), one part, four or more, or a quoted part holding a dot (`` `main.ok`.t ``). A `{{logical}}` placeholder
in dataset SQL is compared by its logical name; a literal name is compared as written. Rules (a dataset is a plain read
of its table):

| Rule | Fails when |
| --- | --- |
| `consumption.out_of_scope` | a dataset, Genie source or model table is outside every scope of its kind |
| `consumption.join` | a dataset uses `JOIN`, `UNION`, `INTERSECT`, `EXCEPT` or a comma list in `FROM` |
| `consumption.aggregation` | a dataset uses `GROUP BY`, `HAVING`, `OVER` or an aggregate function |
| `consumption.no_scopes` | a consumer kind is in use but declares no scopes |
| `consumption.reader_access` | a reader lacks `SELECT` (or `ALL PRIVILEGES`) on a scope in the governance file, on the scope or above it |

Every consumer is `passed`, `failed` or `not_verified` with the reason. A Genie source given by graph `task` has no
table name offline, and a kind with readers but no governance file cannot check access: both are `not_verified`, never
counted as passed.

The SQL is read at token level. `{{ref:<name>}}` is compared by its name and `IDENTIFIER('<name>')` with one literal name
by that name. A read the check cannot resolve offline is `not_verified` and **fails the check**: a table function such
as `read_files(...)` or `range(...)`, `IDENTIFIER(...)` over a parameter or an expression, `TABLE(...)`, `STREAM(...)`,
a path query (`` delta.`/path` ``), a name built at run time, and a dataset in which no table is found at all (`SELECT
1`). Each such read is listed in the verdict's `unresolved` list with its reason; replace it with a literal table name
to have it checked.

The reader is an allowlist: it passes only SQL it fully accounts for. A statement starts with `SELECT`, `WITH`,
`VALUES`, `TABLE`, `FROM` or `(`; each source is followed only by `[AS] alias [(columns)]` and then a join, a clause
keyword (`WHERE`, `GROUP BY`, `ORDER BY`, `LIMIT`, a set operator and so on), `,`, `)`, `;` or the end. Anything else
(`PIVOT`, `UNPIVOT`, `LATERAL VIEW`, `TABLESAMPLE`, time travel, another statement form, unbalanced parentheses) is
`not_verified`, with the unrecognised text named as `unrecognised SQL ...`. Literals and comments follow the
documented Databricks SQL lexical rules: a backslash escapes the next character in a `'...'` or `"..."` literal, an
`r'...'` raw literal has no escapes, and an unterminated literal or comment, or a comment nested inside another, is
`not_verified`.

Exit `0` means no failure and no unresolved read, `4` at least one failure or unresolved read and `3` a configuration or
import error (no `[consumption]` table included); `--json` prints the structured report and `--project` selects the
root.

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

## Map requested elements to built ones

Structural checks cannot tell whether the built panel is what was asked. A fidelity sheet lists each requested element
and the built element that satisfies it; `bricksmith fidelity check` compares the sheet with the dashboard offline and
read-only:

```toml
version = 1
dashboard = "dashboards/sales.py"      # module-level Dashboard values are read

[[element]]
requested = "Total revenue"            # the name the requester used
built = "overview/Revenue"             # <page name>/<widget name, or title>
```

A built element's id is `<page name>/<widget name>`; without a `name`, a counter, table or chart uses its title, a text
box its first line and a filter `dataset.column`. Set `name` on a widget for an id that survives a retitle. A built id
that appears twice is a load error. Rules:

| Rule | Fails when |
| --- | --- |
| `fidelity.unmapped` | a requested element has an empty `built` |
| `fidelity.unknown_built` | `built` names an element the dashboard does not contain |
| `fidelity.unrequested` | a built element is mapped by no requested element |
| `fidelity.duplicate_requested` | the same request is listed twice |
| `fidelity.shared_built` | two requests map to the same built element |

The verdict is `passed` or `failed`. Exit `0` means passed, `4` at least one finding and `3` a sheet or import error;
`--sheet` selects the file (default `fidelity.toml`), `--project` the root and `--json` prints the structured report.
Images are not compared: the sheet proves the mapping, not the look.

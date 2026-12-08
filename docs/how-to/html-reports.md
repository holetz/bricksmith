---
type: how-to
title: "Self-contained HTML reports with a sensitive-column barrier"
description: "How to build tables and charts into one offline HTML file with bricksmith.reports, bind every column to the registry, and have a column classified sensitive refused unless a recorded, expiring decision releases it."
resource: "src/bricksmith/reports/**"
timestamp: "2026-12-06T18:00:00-03:00"
audience: both
authority: current
---

# Self-contained HTML reports with a sensitive-column barrier

`bricksmith.reports` renders tables and charts into one HTML file: inline CSS and inline SVG, no
script, no external URL, font, image or stylesheet, so the file opens offline. Every column and
every series names the registry columns it comes from, and a column classified sensitive is
refused unless a recorded decision releases it. It is a Python API; it needs no extra dependency
and `import bricksmith` does not load it.

## Build a report

```python
from bricksmith.registry import load_registry
from bricksmith.reports import Chart, Column, Report, Series, Table, write_report

registry = load_registry("registry/columns.toml")
report = Report(
    "Orders by region",
    (
        Table("Orders", (Column("region", ("main.sales.orders.region",)),), (("north",), ("south",))),
        Chart(
            "Revenue",
            "bar",
            ("north", "south"),
            (Series("revenue", (10.0, 7.5), ("main.sales.orders.revenue",)),),
            label_sources=("main.sales.orders.region",),
        ),
    ),
)
write_report("out/orders.html", report, registry)
```

A `Column` or `Series` computed from several columns lists all of them as `sources`. Every value is
HTML-escaped. `kind` is `"bar"` or `"line"`.

## The barrier

`check_report` returns `(refused, released)`; `render_report` and `write_report` raise
`ReportRefused` (with `.findings`) and write nothing when anything is refused. The barrier fails
closed: only a source with a non-sensitive classification passes.

| Rule | A source is refused when |
|---|---|
| `report.sensitive` | its sensitivity is in `sensitive_levels` (default `confidential`, `restricted`) |
| `report.unclassified` | the registry column exists but is `unclassified` |
| `report.unregistered` | the table or column is not in the registry |
| `report.unbound` | a column or series declares no sources |
| `report.shape` | a table row has more or fewer cells than the table declares columns, or a block is neither a table nor a chart |

A `report.shape` finding names the row (`<table title> / row <n>`), not a source: no recorded
decision releases it, so a cell outside the declared columns, whose source nobody checked, never
reaches the HTML. The renderer also emits only the declared columns of each row. A block of any other
kind is refused as `<title> / block` and never drawn, by the barrier and by the renderer alike.

The barrier enforces the registry's classification; it does not infer one, so a wrong
classification or a wrong `sources` binding passes with that source's classification.

## Recorded decisions

A decision releases one source until a date. It lives in a TOML file the project reviews:

```toml
[[decision]]
source = "main.sales.orders.revenue"   # the exact column; for an unbound column, "<block title> / <name>"
reason = "approved by the data owner for the quarterly pack"
author = "ana"
expires = "2026-12-31"
```

```python
from bricksmith.reports import load_decisions

write_report("out/orders.html", report, registry, load_decisions("reports/decisions.toml"))
```

All four fields are required and unknown keys fail. A decision covers only its source and only
through `expires`; afterwards the source is refused again and the finding names the expiry. Every
released source is listed in a "Recorded decisions" table at the end of the file, with its reason,
author and expiry.

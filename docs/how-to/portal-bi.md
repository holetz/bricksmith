---
type: how-to
title: "BI screen: dashboards and semantic models"
description: "How to declare the AI/BI dashboards and semantic models of a project so the portal shows source-table freshness and refresh history, and trigger a model refresh."
resource: "src/bricksmith/portal/panels/bi.py"
timestamp: "2026-12-24T10:20:30-03:00"
audience: both
authority: current
---

# BI screen: dashboards and semantic models

The `bi` panel (section BI) answers two questions for analysts: did the data behind a dashboard arrive, and when was
a semantic model last refreshed? It reads the workspace and an optional semantic model provider only when a screen, the
summary or the inbox asks. See [Project portal](portal.md) for serving the portal.

## Declare what the project owns

```toml
[portal]
profile = "my-profile"            # an explicit Databricks profile, never DEFAULT

[portal.bi]
dashboards = ["Sales overview"]   # display names or dashboard ids; only these are listed
stale_hours = 24                  # a source table older than this is stale (default 24)

[portal.bi.semantic]              # optional
provider = "powerbi"
workspace_id = "<Power BI workspace id>"
models = ["<dataset id>"]
tenant_id = "<tenant id>"
client_id = "<service principal client id>"
client_secret_env = "POWERBI_CLIENT_SECRET"   # or: secret_scope = "<scope>" and secret_key = "<key>"
```

An unknown key, a missing secret source, an empty `[portal.bi.semantic]`, a `stale_hours` that is no finite positive
number or a provider that is not `powerbi` is refused with what is accepted, and the panel is *not known*. Without a
declaration the panel reports `unknown` and says what to declare.

## Dashboards

The *Dashboards* view lists each declared AI/BI (Lakeview) dashboard in one table, with a name filter, the state of its
source data, how many of its source tables are stale and its owner. The side detail of the chosen row shows the last
edit and the **freshness of its source tables**: the `catalog.schema.table` names its dataset queries read, each with its
last update and a word (`fresh`, `stale`, `unknown`). A table whose update time cannot be read is `unknown`, never
`fresh`. Names that are not three-part (a view of the same schema, a table function) are listed as not read. A declared
name the workspace does not have is listed as not found by its place in the setting (*entry 2 of [portal.bi]
dashboards*), with the state `unknown`: it may have been renamed or removed, or the profile may not see it.

## Semantic models

The *Semantic models* view shows each declared model's latest refresh status, start and duration, its recent refreshes as
small bars and, in the side detail, the history. **Refresh** asks the provider to refresh the model; it needs the
`operator` role and a read-only portal does not offer it. A refresh that is already running (HTTP 409 from Power BI)
shows a warning, not an error. The service principal's secret is read only when a token is needed and never appears in a
read, a summary or an error.

When a model's history cannot be read, the screen says how many, and the failed and running figures say *at least* or are
left out. The same holds for stale figures when a source table cannot be read or named; such a dashboard is never
*fresh*. A later read that fails keeps the last answer and says it may be out of date.

## In the summary and the inbox

The panel is `attention` when a source table is stale or a model's latest refresh failed, `running` while a refresh runs,
`unknown` when a declared dashboard was not found or not asked for, a dashboard has a source that could not be read, or a
model's latest refresh is not known, and `ok` otherwise. The summary tells the place of the dashboards that were not found and the
models whose history could not be read, by its place when the provider gives no name. Each stale dashboard, each one not found, each failed model and each model with
an unread history is an inbox item that opens this screen; the navigation counts the same items.

## Add another provider

Any object with `name`, `models()`, `history(model, top)` and `trigger(model)` satisfies
`bricksmith.portal.bi.semantic.SemanticModelRefresh`; pass it to `BI(semantic=…)` in a panel of your own
(see [Project portal](portal.md)).

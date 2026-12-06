The portal gains a **Costs** panel (Engineering section): DBU spend and list-price money of the project's jobs from
`system.billing.usage` joined to `system.billing.list_prices`, `system.lakeflow.jobs` and `job_run_timeline` through
a SQL warehouse (named parameters only, scoped to the bundle's job ids), with spend per day and per job, the failed
runs and what they wasted, a monthly budget with forecast and burn-down, and the warehouse cost of the portal's own
reads. `[ops.budgets]` gains the optional `max_monthly_dbus` and `max_monthly_cost`; the summary is `attention` while
the month is over budget or forecast to be. `SystemTablesUsageProvider` is a `UsageProvider` over the same reads. See
[Costs in the portal](docs/how-to/costs.md).

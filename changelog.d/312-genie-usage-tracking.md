Genie usage tracking: the `GenieUsageTable` task base loads Genie messages, feedback, benchmark results and warehouse
cost into declared merge tables (`usage = "messages" | "feedback" | "benchmarks" | "cost"`). The sources are the
Genie API, the portal's triage log, the runs `bundle genie-test` stores, and `system.billing`. Message text is
excluded unless `usage_include_text` is set and the target's `catalog.schema` is listed in `usage_text_scopes`.
`bricksmith.dab.genie_usage.usage_dashboard()` declares a tracking dashboard over the four tables with dashboards as
code. See [Genie spaces as code](docs/how-to/genie-spaces.md#track-usage-and-feedback).

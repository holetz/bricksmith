Stability SQL alerts as bundle resources: `bricksmith.monitor.stability.bundle.stability_alerts(...)` renders one
Databricks SQL alert per declared condition (`critical`, `open`, `red`, `failed`) over the stability views, delivered
to declared notification destination ids and user names (opt-in; at least one is required, URLs are refused).
`load_alert_resources` opts in from `databricks.yml` with the `alert_destination_id` variable. Rendering is
deterministic and tested offline; live evaluation and delivery are unproven on Free. See
[Data stability](docs/how-to/stability.md#sql-alerts).

The monitoring app is declared from Python bundle resources: `bricksmith.app.bundle` (`monitoring_app`,
`load_resources`) emits a Databricks App running `bricksmith app --on-behalf-of`, bound to a SQL warehouse (`CAN_USE`)
and optionally the reprocess job (`CAN_MANAGE_RUN`), with the `sql` user API scope. The `bundle` extra now needs
`databricks-bundles` 1.28 or later.

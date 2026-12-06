Dashboards as code for any project. `bricksmith.dashboards` declares an AI/BI dashboard in Python (datasets whose SQL uses
`{{logical}}` table placeholders, filter, counter, table, chart and text widgets, pages on a grid) and `render` resolves the
placeholders per deploy target, derives stable widget ids and fails with a `ValidationError` when a widget reads a column
its dataset does not select, a dataset or placeholder is unknown, ids repeat or the layout overlaps.
`dashboards.bundle.dashboard_resources` returns the bundle resource. The stability dashboard is re-expressed on it with
unchanged output (golden files). A Free Edition deploy created the dashboard, a second deploy changed nothing and the
destroy removed it. See [Dashboards as code](docs/how-to/dashboards-as-code.md).

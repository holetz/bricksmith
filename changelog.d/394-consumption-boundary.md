A consumption boundary for dashboards, Genie spaces and semantic models. `[consumption]` in `bricksmith.toml` declares the
scopes each consumer kind may read and the readers that must hold read access; `bricksmith consumption check` fails offline
on a dashboard dataset, Genie source or semantic-model table outside the scopes, on a dataset that joins or aggregates, and
on a reader without a `SELECT` grant in the governance file. Results are `passed`, `failed` or `not_verified` with the
reason. See [Dashboards as code](docs/how-to/dashboards-as-code.md).

One model per segment: `segmented = True` on a `Train`, `Evaluate` or `Predict` task expands it at discovery into one
node per segment of its model spec (`[segment=<name>]`, `{segment}` in outputs). The helpers keep the segment's rows,
register `<catalog>.<schema>.<model>__<segment>` and tag runs and versions with `bricksmith_segment`; a segment declared
`passthrough = true` gets a predict node that writes null scores and no train or evaluate node. `bricksmith model ...`
takes `--segment`, and the helpers write plain rows when the table I/O has no Spark session. See
[Models](docs/how-to/models.md#one-model-per-segment).

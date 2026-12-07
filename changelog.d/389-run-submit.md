`bricksmith run submit --sheet FILE` runs a saved load sheet as a one-off job on a named compute (`serverless` or a
`[bundle.clusters]` name), with the sheet's ceiling as the run's timeout. It previews the run, its estimate, ceiling
and cost (`--rate`) by default and submits only with `--apply`, after the compute policy check; a second active run
of the same target is refused as `duplicate_run`. The deployed entrypoint accepts `--sheet FILE`. See
[Planning, running and replaying tasks](docs/how-to/running.md).

Per-job classic compute: declare job clusters in `[bundle.clusters.<name>]` and select one with `cluster = "<name>"` on a
job. A job without `cluster` stays on serverless exactly as before, `[bundle] compute` still refuses anything but
`serverless`, and a clustered job renders `job_clusters`, `job_cluster_key` and task `libraries` and may run `SparkSubmit`.
An unknown cluster is `unknown_cluster`. Resource snapshots gain an empty `cluster` field, so their fingerprints change
once. Live runs on a classic cluster are unproven (Free Edition has serverless only). See
[Classic job clusters](docs/how-to/bundles-and-jobs.md#classic-job-clusters) and decision 0032.

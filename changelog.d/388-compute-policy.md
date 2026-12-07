A compute policy per target and origin: `[targets.<name>]` accepts `compute` (the compute the target allows) and
`origin_compute` (a list per workspace principal that replaces it). Real runs check their context's compute, and
`bundle apply --apply` and the Genie preflight deploy check every job's compute (`serverless` or `job-cluster:<key>`)
before anything starts; a disallowed compute exits 4 as `compute_not_allowed`. Previews and plans never refuse. See
[Bundles and jobs](docs/how-to/bundles-and-jobs.md).

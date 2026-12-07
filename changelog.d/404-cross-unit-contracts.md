Contracts between deployment units: an edge from a job of one unit to a producer in a job of another needs a
`run_job`, `trigger` or `external` contract, else validation fails with `cross_unit_edge`. A job started across units
is resolved by name at deploy time — `bundle plan --unit` and `bundle apply` look it up in the workspace (a
development-mode copy of the current user first) and hand the id to the loader through `BRICKSMITH_JOB_IDS`, so no
identifier enters a project file. Deploy order follows `run_job` contracts (`unit_cycle` on a cycle), and `bundle units`
lists each unit's `after` units, the contracts and the order. See [Bundles and jobs](docs/how-to/bundles-and-jobs.md#contracts-between-units).

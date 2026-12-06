`bricksmith tasks affected --base REF` selects what a diff affects, offline: the working tree against the merge base of
`REF` and `HEAD` maps to the tasks whose code changed (through a static import graph) and every task downstream, then
to the Genie spaces and dashboards that read an affected output, the docs that name one and the test files that import
or name the changed code. A path no rule maps selects everything. `tasks list --affected --base REF` filters the task
list; an optional `[affected]` table in `bricksmith.toml` sets the docs, tests and module roots, the dashboard files and
the global and ignored globs. See [Select what a diff affects](docs/how-to/affected.md).

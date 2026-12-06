**Registry on task writes**: `run apply` and `model train --apply` now load the project's column registry
(`registry/columns.toml`, or `[registry] file` in `bricksmith.toml`) into the default Spark backend, so registry
`checks` and `not_null` run before each write to a declared table and its comments and properties apply after it,
matched by the task's logical output name. A project with a registry whose data breaks those rules now fails the
write; `[registry] writes = false` opts the project out and `enforce_registry_constraints = False` one table.

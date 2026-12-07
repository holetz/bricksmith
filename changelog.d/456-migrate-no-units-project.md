`bricksmith bundle units migrate --from-project` moves a project that deployed as one bundle into its newly declared
units: the working tree's resources are unbound in the project root and bound into the units that own them now, with the
same preview by default, `--apply` and zero-recreation check as `--from`. The project-root bundle is retired afterwards.
See [Moving resources between units](docs/how-to/bundles-and-jobs.md#a-project-that-has-no-units-yet).

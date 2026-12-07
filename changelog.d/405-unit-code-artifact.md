A versioned code artifact per deployment unit: `[bundle.artifact]` (`package`, `source` with `{version}`) and a
`version` on each unit make the unit's jobs depend on that version of the project's wheel and run their bricksmith
tasks with `--project package:<name>`, which `bricksmith-run` resolves to the installed package; a unit running
bricksmith tasks without a pin fails with `unpinned_unit`. `bricksmith tasks affected --base REF --units` names the
units a diff reaches — task code (without the downstream closure), unit roots, owned Genie spaces and version-only
changes of `bricksmith.toml`. See [Bundles and jobs](docs/how-to/bundles-and-jobs.md#versioned-code-artifact) and
[Select what a diff affects](docs/how-to/affected.md#name-the-deployment-units-a-diff-reaches).

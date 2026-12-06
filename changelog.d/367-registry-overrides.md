Column overrides are declarations in the registry: `[[overrides]]` entries carry a `reason`, an `author` and an `expires`
date. `registry check --project` accepts a task type that matches an unexpired declaration, fails an undeclared
difference (`registry.type_mismatch`, now classified as `promote` or `human decision`), fails `override.expired`,
`override.table_unknown` and `override.column_unknown`, and warns `override.unused` (remove). See
[Registry and naming checks](docs/how-to/registry.md#declare-column-overrides).

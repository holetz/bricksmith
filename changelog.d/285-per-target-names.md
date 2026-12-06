Physical names per deploy target: `bricksmith.toml` gains `[targets.<name>]` tables with per-target
`mappings.catalogs`/`mappings.schemas` overlays and `catalog_prefix`/`schema_prefix` (with `{user}` and `{branch}`
from `BRICKSMITH_USER`/`BRICKSMITH_BRANCH`). The target in force (`--target`) selects them in the graph, plans and
bundle resources; task ids never change. A target may opt in to `read_fallback = ["shared", "prod"]`: `run plan` binds
each read whose producer does not run to the first level whose table exists (Unity Catalog `tables.exists`, behind
the `TableInspector` protocol), shows the level on the read binding and records it in the plan, so a reviewed plan
applies without probing again. Writes never fall back. See [Bundles and jobs](docs/how-to/bundles-and-jobs.md) and
[Running](docs/how-to/running.md).

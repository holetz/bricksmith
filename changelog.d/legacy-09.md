`bricksmith.quality.dimensions` and the portal's Quality panel (Engineering): a project declares in
`[portal.quality]` a closed list of quality dimensions, the evidence that serves each (check, freshness, readiness,
lineage, retention or document) and optional per-dataset deadlines; the library evaluates each evidence as proven,
failing, stale or missing from a JSON outcomes ledger, and the screen shows the dimension grid, evidence with its
source, the gaps and a "turn gap into spec" action. See the [portal guide](docs/how-to/portal.md).

Publication gate: `bricksmith quality gate` judges the staging tables of a staged run before anything is published,
declared per table or group with quality checks, the stability light and a numbers contract. Each table is `passed`,
`failed` or `not_verified` (never read as passed); the gate is held (exit 4) for a failure or, unless
`--allow-unverified`, for an unverified table, and its report is stable JSON with a fingerprint. See
[Comparing data and checking quality](docs/how-to/quality.md#publication-gate).

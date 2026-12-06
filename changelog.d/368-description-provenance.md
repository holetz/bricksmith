Registry descriptions can carry `reviewed` and `verified_against` (commit and code location) stamps. `registry check
--repo <root>` fails `provenance.stale` when the cited code changed since the stamped commit (warning
`provenance.unverifiable` when git cannot show it), and `bricksmith registry provenance` reports coverage. See
[Registry and naming checks](docs/how-to/registry.md#stamp-descriptions-with-provenance).

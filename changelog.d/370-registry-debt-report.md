`bricksmith registry debt` reports every exemption (preset exceptions, registry overrides and baselined findings) per rule
with its age and expiry, and enforces per-rule ceilings that only decrease: debt above a ceiling fails,
`--write-ceilings` never raises one, and `--against <git-ref>` fails a raised ceiling. Exceptions and overrides accept an
optional `since` date for the age. See [Report exemption debt](docs/how-to/registry.md#report-exemption-debt).

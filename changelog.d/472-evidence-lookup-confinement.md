`evidence_lookup` of the MCP server stays inside `--evidence-dir`. A contract named with dots only (`..`, `.`) is refused
as "no stored evidence", and a contract folder or a `*.json` file whose resolved path (symlinks followed) leaves the
evidence directory is neither listed nor read. Nothing refused before is accepted now; a symlink that stays inside the
evidence directory still works.

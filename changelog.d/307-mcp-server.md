`bricksmith-mcp` is a read-only Model Context Protocol server over stdio: offline `graph_lookup`, `lineage_lookup`
and `catalog_lookup` over the project, and, with an explicit profile and SQL warehouse, `run_diagnosis`,
`table_freshness` (last data change from Delta history) and a guarded `query` that accepts one `SELECT`/`WITH`
statement with a row cap and refuses everything else before it runs. `initialize` and `tools/list` work offline and
no credential is stored. The protocol uses only the standard library; the new `mcp` extra adds the Databricks SDK for
the workspace tools. See [Read-only MCP server](docs/how-to/mcp-server.md).

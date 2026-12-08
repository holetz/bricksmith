Security: the MCP `query` tool under a narrowing `[slice]` keeps its raw-text check and adds a lexer, refusing when
either one does, so a comment marker inside a string literal (`SELECT '/*' AS x, t.* FROM main/**/.shop.orders t`) no
longer hides a sliced table. `IDENTIFIER(...)`, `EXECUTE`, `table_changes(...)`, `cloud_files(...)`, every `read_*(...)` reader and a quoted
path relation are refused outright, and a relation reference that is not a plain name fails closed. A view or function
defined over a sliced table is read whole, a stated limit. See [MCP server](docs/how-to/mcp-server.md).

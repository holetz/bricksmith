Security: the MCP `query` tool under a narrowing `[slice]` now refuses a qualified dynamic or path function such as
`system.builtin.read_files(...)` or `builtin.table_changes(...)`, matching the last part of the function name whatever
qualifies it. `EXECUTE` refuses only as a keyword of the statement, so the word inside a string literal or a comment no
longer refuses, and a JSON path field such as `x:from` is no longer read as `FROM`. Every statement refused before the
lexer is still refused. See [MCP server](docs/how-to/mcp-server.md).

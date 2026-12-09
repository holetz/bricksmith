Security: the MCP `query` tool's read-only guard and its `[slice]` scope check now end a line comment where the Spark
lexer does, at `\r` or `\n` and continued over a backslash-newline, and refuse a statement whose line comment that rule
and the first-newline reading end in different places ("a line comment read two ways"). A second statement could
before pass behind a lone carriage return (`SELECT 1 -- c\rUNION ALL SELECT 1; DELETE ...`). Every statement refused
before is still refused. See [MCP server](docs/how-to/mcp-server.md).

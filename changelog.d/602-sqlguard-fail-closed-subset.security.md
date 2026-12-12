Security: the MCP `query` guard no longer mirrors Spark's lexer. It refuses, before any reading, a text that contains
`--`, `/*`, `*/`, a backslash, `$$` or a control character other than tab, CR and LF, even inside a literal, and then
checks statements and keywords with only quoted runs blanked. Every reader splits such a text the same way, which
closes the class of comment and escape mismatches behind the earlier bypasses. Queries with comments or backslashes are
now refused with a message saying how to rewrite them. The guard refuses more, never less, and the MCP server guide
names the server's read-only identity as the security boundary (decision 0041).

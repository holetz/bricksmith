Security: the MCP `query` guard no longer nests a block comment on a `/*+` inside a comment. Spark's lexer
(`BRACKETED_COMMENT`) never opens a nested level there, so `SELECT 1 /* /*+ */ ; DROP TABLE t -- */` hid a second
statement from the guard that Spark runs. Comment and string handling now follows `SqlBaseLexer.g4`, the slice scope
lexer shares the same block-comment rule, and an adversarial table pins each reading. The guard refuses more, never less.

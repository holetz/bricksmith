MCP SQL guard. A `*/` outside a comment is refused: Spark lexes it as a hint-end token by longest match, so a `/*` that
shared its `/` (`SELECT 1 */* ; DROP TABLE t */`) was blanked by the guard while Spark read the code in it.

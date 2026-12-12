Security: the MCP `query` read-only guard now nests block comments like the Spark lexer. `/* /* */ ' */` was read as a
comment followed by a quoted literal, hiding a second statement (`; DROP TABLE …`) that Spark reads as code. A `/*+`
hint comment, which is code to Spark, is now refused. The guard refuses more, never less.

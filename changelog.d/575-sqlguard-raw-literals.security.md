Security: the MCP `query` read-only guard no longer misreads Spark raw string literals. `r'\'` (or `R"\"`) was read as
an escaped quote, so a literal could swallow a following `; UPDATE …` hidden in a trailing comment and pass as one
statement. A raw literal now ends at its next matching quote, so the guard refuses more, never less.

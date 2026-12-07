Genie agents can be declared in full as code: SQL expressions (filters, fields and measures), trusted parameterized
queries, metric views, MCP connections for Agent mode, excluded columns, join instructions and aliases, deployed ids
kept as `uid`, and any other serialized field kept verbatim as an `ExtraField`. `bundle genie-import` writes a
declaration from a deployed agent (preview by default, `--apply` writes the file, `--file` works offline), reporting
unknown and normalized fields, and `genie-preflight` now checks metric views like tables.

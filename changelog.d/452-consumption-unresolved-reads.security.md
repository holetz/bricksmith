Security: `consumption check` no longer passes a dataset whose reads it cannot resolve. A query reading through
`read_files(...)`, `IDENTIFIER(...)` or a `{{ref:...}}` placeholder named no table, so it passed the scope check while
reading outside the declared scopes. `{{ref:<name>}}` and `IDENTIFIER('<name>')` are now resolved and checked; any
other unresolved read (a table function, a parameter, a path query, no table at all) is `not_verified`, listed in the
verdict's `unresolved` field, and fails the check with exit 4. See
[Dashboards as code](docs/how-to/dashboards-as-code.md).

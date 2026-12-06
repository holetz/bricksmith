External database introspection and partitioned Spark JDBC reads. `SqlConnector` now implements the
`DatabaseConnector` protocol: `table_exists`, `columns` (name, declared type, nullability) and `delete_where`, which
deletes the rows matching an equality condition in one transaction and refuses an empty condition or an unknown table
or column. Introspection follows a `sqlite` or `ansi` (`information_schema`) dialect, inferred from the driver.
`SparkJdbcSource` with `JdbcPartitioning` builds a Spark JDBC read split on a column, with bounds given or read as
`MIN`/`MAX` through a connector and secret references resolved only when the read is built. See
[External inputs, connectors and volume artifacts](docs/how-to/external-io.md#introspection-and-guarded-deletes).

**Fixed**: `SqlRunner.run` returns every row of a SQL statement's result. It read only the first chunk, so a larger
result lost its other rows with no error in the task queue, the milestone ledger, the monitors, the costs command and
every other caller. A result the API truncated, or one with a chunk that cannot be read, now raises an error that names
the statement; `timeout_seconds` also bounds the reading of the chunks. The `whole` option is gone, and the Costs panel
shows a figure read from several chunks.

`bricksmith-run` returns normally when the run succeeds: raising `SystemExit(0)` made a Databricks job task report
every successful run as failed. A non-zero code still ends the process with that code. The model monitor's serving
alerts table no longer carries `run_id` twice (its own and the serving stamp's), which made its creation fail.

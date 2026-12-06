A failed or blocked task now fails its Databricks job task: `bricksmith-run` ends the process with the run's exit code
(`SystemExit`), because a `python_wheel_task` ignores a returned value and the run used to end SUCCESS. A monitor
check that errors under the default `gate.on_error: warn` still does not fail the task; use `on_error: fail`. Redeploy
the bundle to pick up the new entry point.

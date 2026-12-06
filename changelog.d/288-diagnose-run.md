`bricksmith ops diagnose --run-id N` diagnoses a failed Databricks job run (or one task run) from its id with the
explicit profile: it reads each failed task's output, strips terminal colour codes, rewrites workspace paths to
repo-relative ones, redacts secrets and prints the end of each traceback (`--json` for machines). The portal's Jobs
screen shows the same summary through a Diagnose button on each failed run (read-only, bundle runs only). The
report-based `--report-in ... --task` form is unchanged. See [Operations](docs/how-to/operations.md).

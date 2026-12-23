**Fixed**: Jobs, Runs, Models, BI and Quality no longer miss a failure in silence. A run counts as failed in the last 24
hours by when it ended, whatever ran after it, and Jobs and Runs say *at least* or read `unknown` when they could not read
everything. A cut model list with no known alert is `unknown`, the BI summary names declared dashboards that were not found,
and a milestones file that cannot be parsed is an error with its path (`read_milestones` now raises `ConfigError` for it)
instead of a list of overdue deliveries. See [Jobs and runs](docs/how-to/jobs-and-runs.md).

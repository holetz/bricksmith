Staged runs: `run apply --stage` (and `run plan --stage` to preview) writes every output to a staging name derived
from its consumed physical name (`[staging]` in `bricksmith.toml`, default schema suffix `_staging`), and later tasks
of the same run read those staging tables; consumed tables do not change. Each staging table is first seeded as a
deep clone of its consumed table, the plan records the rule and every staged target's consumed name, and a reviewed
staged plan goes stale when `[staging]` changes. See [Planning, running and replaying tasks](docs/how-to/running.md#staged-runs).

Execution slices: a project declares one slice dimension and its column per table under `[slice]` in `bricksmith.toml`,
and `run apply --slice VALUES|@SET|all` (or `BRICKSMITH_SLICE`, or the target's default) runs on part of the data.
Reads of declared tables are filtered to the slice, writes replace only its rows and refuse rows outside it, and every
write records its scope in `bricksmith.slice.*` table properties. An empty selection is an error; `all` is the only
way to run everything. See [Planning, running and replaying tasks](docs/how-to/running.md#execution-slices).

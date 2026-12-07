A load sheet whose plans are staged is now stale once `[staging]` in `bricksmith.toml` changes, as a reviewed staged
plan already was: `bricksmith run apply --sheet`, the deployed entrypoint's `--sheet` and `bricksmith run submit` refuse
it with `stale_plan` (exit 4) before any write or upload, and `--stage` together with `--sheet` is refused.
See [Staged runs](docs/how-to/running.md#staged-runs).

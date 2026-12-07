Rolling a published group back: `bricksmith publish rollback <record> [--out FILE] --apply` restores every table of a
group to the version its publish record holds (`RESTORE TABLE … TO VERSION AS OF`, or a drop for a table that did not
exist), keeps going past a failed restore, records it as `undo_failed` with the statement to finish it by hand, and can
be run again to finish only those. Without `--apply` it only previews. Publication can also refuse when table history is
kept for less than declared: `[publish] min_retention_days = 7` in `bricksmith.toml` checks the shorter of the Delta log
and deleted-file retention of every existing destination before the first swap. See
[Publishing a staged run](docs/how-to/publishing.md).

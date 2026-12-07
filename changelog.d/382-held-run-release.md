Holding a run the gate stopped: `bricksmith publish --plan <staged plan> --gate-report <gate report> --hold <file>` judges the
publication group against the gate and, when a table failed or could not be verified, writes a hold record, sends a notice
(`--notify`) and exits 4 without publishing; staging is left untouched. `bricksmith publish release --hold <file> --by <name>
--reason <text>` records who released the group and why, and the next `publish --apply` publishes it; `bricksmith publish discard
--hold <file> --by <name> --reason <text> --apply` drops the staging tables. Nothing releases automatically. See
[Publishing a staged run](docs/how-to/publishing.md#holding-a-run).

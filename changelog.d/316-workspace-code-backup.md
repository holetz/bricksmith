Workspace code can be backed up to a volume. `bricksmith ops backup-code` (and `bricksmith.ops.run_backup`) walks the
folders declared in `[ops.backup]` or passed with `--folder`, keeps only code (extension allow-list, notebooks exported
as source, size cap, hidden and Git folders skipped) and writes one `<volume>/[<prefix>/]<date>/<folder>.tgz` archive per
folder. It previews by default and writes only with `--apply`. See [Operations](docs/how-to/operations.md).

`bricksmith schema guard --base <ref>` fails (exit 4) when a table task removes a column or makes a narrowing or
incompatible type change since a git ref without declaring it (`renames`, `destructive`, `narrowing`, `incompatible`).
It builds both declared snapshots statically, with no workspace access. See [Schema evolution](docs/how-to/schema-evolution.md).

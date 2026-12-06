`bricksmith schema relocate MAP` renames or moves Delta tables from one relocation map: a read-only preview by
default, `--apply` to run. Same-catalog moves are `ALTER TABLE ... RENAME TO` and keep their Delta history;
cross-catalog moves are a deep clone only with `allow_copy`. Each move is checked for row count and history,
journaled so a failed run resumes, and refused while an active job run references a moved name.
`bricksmith schema codemod MAP` rewrites the literal references in a repository from the same map.
See [Schema evolution and maintenance](docs/how-to/schema-evolution.md).

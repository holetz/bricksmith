The catalog can be browsed page by page. `bricksmith catalog render --pages DIR` writes an index (schemas, a downstream
index of every table and the external resources read), one page per schema and one per table with its columns,
producers linked to their source file and line, upstream tables, external reads found statically and downstream
consumers grouped by scope when there are many; `--workspace-url` adds Catalog Explorer links. Pages are byte-identical
across runs and stale generated pages are removed. `--live` now also reads each table's size, file count and partition
columns from `DESCRIBE DETAIL` (metadata only, never a data scan). A Free Edition run read the detail of a partitioned
table. See [Offline catalog](docs/how-to/catalog.md).

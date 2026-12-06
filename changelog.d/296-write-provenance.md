Write provenance: every table write the runner makes records its task id, run id, plan fingerprint and code revision
in the Delta commit `userMetadata` and in `bricksmith.last_write.*` table properties. `catalog render --live` shows each
table's last write, and `bricksmith.storage.read_provenance` reads it. Databricks serverless refuses the commit-metadata
setting, so there the properties commit is the record (its history entry lists the properties). See
[Writing tables](docs/how-to/writes.md#write-provenance) and [Offline catalog](docs/how-to/catalog.md#last-writes).

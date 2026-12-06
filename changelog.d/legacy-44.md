The monitoring app can read its serving tables from Lakebase (the `postgres` extra): `bricksmith app --serving
--lakebase-instance` (Provisioned) or `--lakebase-endpoint` (Autoscaling) answers status, alerts, incidents and the
series index from snapshot-synced copies, as the caller, with a credential minted per pooled connection; any Lakebase
failure is answered by the warehouse and counted at `/api/lakebase`. Delta stays the system of record: every write
goes through the warehouse and starts the snapshot sync (`--lakebase-sync`, at most once per 30 s), and a run with
`serving_sync` starts it once the serving tables are written. `bricksmith.app.bundle.lakebase_resources` declares a
Provisioned instance, its database catalog and the synced tables; `monitoring_app(lakebase_instance=...)` binds the
app to the database.

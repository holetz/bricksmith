The durable task queue is proven on a Databricks workspace: two worker processes share a queue on a Unity Catalog
table through a SQL warehouse and Databricks Connect, a killed worker's task is taken over after its lease, and a stale
token is refused. Fixed: `DeltaQueueStore` read every row as `suspect` through a SQL warehouse, whose answers are text.
See [the evidence](docs/project/evidence/queue-workspace-free.md).

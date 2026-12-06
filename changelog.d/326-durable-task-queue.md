`bricksmith.runner.queue` freezes a plan into a durable task queue that several worker processes share:
`freeze_plan`, `run_worker` (lease claims confirmed by a fencing token, heartbeat renewals, reclaim after a lost
worker's lease expires, dependents of a failure blocked) and `queue_report`. `bricksmith.runner.queue_delta` keeps
the queue in a Delta table (`DeltaQueueStore`, `SparkStatements`); a restarted run continues without redoing
finished tasks. See `docs/how-to/running.md` §Sharing a run between workers.

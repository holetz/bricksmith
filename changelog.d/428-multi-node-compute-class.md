**Multi-node compute class**: `bricksmith.runner.compute_class.MultiNodeClass` declares a worker class with one
on-demand driver and executor nodes for an exclusive queue task that does not fit one node. Its cost per hour is the
driver's rate plus each executor's, declared by the project; `with_classes` puts it into the launcher's settings, which
refuse a ceiling below that cost, and `simulation_rates` into the simulator. `run_worker(..., worker_class=NAME)`
claims only that class's tasks (`ops = {"worker_class": NAME}`), and `ThreadWorkerPool(work, with_class=True)` passes
the class to the worker body. A classic cluster may declare `spot_executors = "aws" | "azure" | "gcp"` to keep the
driver on demand and run executors on spot with fallback; clusters without it render unchanged. One-time
snapshot change: the new `ClusterResource` field adds one empty key to the resource snapshot JSON of every project
with a cluster, so that snapshot's fingerprint changes once; snapshots written before still load. The out-of-memory
diagnosis names the multi-node route.

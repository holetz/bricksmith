**Queue dispatch simulation**: `bricksmith run simulate --plan FILE` replays a recorded run of the run log under the
queue's dispatch rules, with each task's recorded outcome and span, failures blocking their dependents, and workers
arriving when they started their first task. Priorities come from the other runs' estimates, never from the replayed
spans. It reports the wall time against the recorded one (10% tolerance) and, per worker class
(`ops = {"worker_class": NAME}`), worker, startup, busy and idle hours and the cost with `--rate`; `--workers`,
`--startup` and `--max-weight` try another setup. Nothing is executed.

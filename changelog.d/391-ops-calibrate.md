`bricksmith ops calibrate` reads the per-task Spark metrics of the run log and proposes a profile and a scheduling
weight per task, flagging tasks whose latest runs drift from the median. It is read-only: nothing is applied. See
[Operations](docs/how-to/operations.md).

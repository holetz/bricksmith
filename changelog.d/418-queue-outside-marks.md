Operators can record on an open queue a task resolved outside it and reopen a task with its finished descendants:
`bricksmith.runner.queue_marks.mark_outside` (a reason plus a Delta history proof of a write after the queue opened),
`mark_excluded` (out of this run) and `reopen`, each a preview unless `apply=True`. States stay the same; the origin
(`queue`, `outside`, `excluded`) is a new queue column and a field of the task's result in `queue_report`, and
`DeltaQueueStore.ensure` adds the new columns to an existing queue table. See
[Resolving a task outside the queue and reopening a subtree](docs/how-to/running.md#resolving-a-task-outside-the-queue-and-reopening-a-subtree).

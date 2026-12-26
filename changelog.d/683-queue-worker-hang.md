`DeltaQueueStore` no longer takes every failed Spark job for a concurrent update: an error that is not a conflict, such
as a table file that cannot be read, is raised at once instead of being retried for hours, and the wait between two
tries of a conflicting update is at most 10 seconds, unless a `backoff` above 10 seconds raises that limit.

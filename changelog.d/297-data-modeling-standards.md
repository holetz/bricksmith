Data-modeling standards in `docs/standards/data-modeling/`: choosing a grain and keys, which table base fits which
update pattern, stating and checking join cardinality, and collapsing a source to the target grain with the latest
row and a tie-breaker instead of `max`. A synthetic test shows `max` keeping a stale row where latest-by-timestamp
keeps the current one.

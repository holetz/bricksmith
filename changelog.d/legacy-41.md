Two monitored tasks of one job no longer fail when they race to create a shared monitoring table: a write that finds
the table already created (`TABLE_OR_VIEW_ALREADY_EXISTS`, `DELTA_TABLE_ALREADY_EXISTS`) is retried and lands as a
merge, in both the stability and the model monitoring hooks.

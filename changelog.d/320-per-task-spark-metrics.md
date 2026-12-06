`run apply --spark-metrics` (and `run_plan(spark_metrics=...)`) records per-task Spark resource metrics: each task run
gets its own Spark job group, and its report entry, `task_finished` event and run-log record carry one row with CPU
time, input/output, shuffle and spill bytes and job and stage counts. Without a classic SparkContext (serverless,
Spark Connect) the row says why there are no numbers. See [Planning, running and replaying tasks](docs/how-to/running.md).

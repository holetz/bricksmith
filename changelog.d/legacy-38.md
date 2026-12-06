Class-based monitor tasks can turn on the serving tables and the Lakebase sync: `StabilityMonitor` accepts
`stability_serving` and `stability_serving_sync`, and `ModelMonitor` accepts `monitoring_serving` and
`monitoring_serving_sync`. The model monitor also gains a `views` option (`monitoring_views` on a class) that creates
its dashboard views after the run, like `stability_views`, so the monitoring app's overview no longer fails with
`TABLE_OR_VIEW_NOT_FOUND` on a missing view until someone runs the printed DDL by hand.

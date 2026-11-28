from bricksmith.tasks import Task


class CustomerFeatures(Task):
    """Raw columns plus the time each feature value was observed (here: the snapshot date)."""

    operations = ("overwrite",)

    def run(self, ctx):
        from pyspark.sql import functions as f  # noqa: PLC0415 - Spark loads only when the task runs

        snapshots = ctx.read("customer_snapshots")
        ctx.write("customer_features", snapshots.withColumn("feature_time", f.col("snapshot_date")))

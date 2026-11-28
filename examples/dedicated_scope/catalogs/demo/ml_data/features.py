from pyspark.sql import functions as f

from bricksmith.tasks import Task


class CustomerFeatures(Task):
    """Raw columns plus the time each feature value was observed (here: the snapshot date)."""

    operations = ("overwrite",)

    def run(self, ctx):
        snapshots = ctx.read("customer_snapshots")
        ctx.write("customer_features", snapshots.withColumn("feature_time", f.col("snapshot_date")))

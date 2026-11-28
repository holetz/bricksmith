"""A monthly slice: each run replaces one month of ``plan_spend_monthly`` and nothing else.

Without ``--period`` the run takes the last completed month (``lag = 1``); ``--period 2026-03-15`` normalises to
the month end 2026-03-31, and ``--period 2026-01-01..2026-03-31`` runs every month end in the range, oldest first.
"""

from bricksmith.tasks import SliceTable


class PlanSpendMonthly(SliceTable):
    """Total spend per plan at each month-end snapshot, partitioned by ``closing_date``."""

    comment = "Spend per plan at a month-end snapshot"
    schema = {
        "plan": "string",
        "spend": {"type": "double", "comment": "Sum of customer spend"},
        "closing_date": {"type": "date", "comment": "Month end of the snapshot"},
    }
    partition_by = "closing_date"
    period = "month_end"

    def build(self, ctx):
        from pyspark.sql import functions as f  # noqa: PLC0415 - Spark loads only when the task runs

        snapshots = ctx.read("customer_snapshots").where(f.col("snapshot_date") == ctx.period.key)
        totals = snapshots.groupBy("plan").agg(f.sum("spend").alias("spend"))
        return totals.withColumn("closing_date", f.lit(ctx.period.end))

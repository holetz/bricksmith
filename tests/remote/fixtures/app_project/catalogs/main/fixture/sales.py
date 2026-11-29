# ruff: noqa: ANN001, ANN201, RUF012 - a task declares its monitor settings as plain class attributes
"""A monthly table whose last month drifts, monitored for stability: the run opens an alert the app can act on."""

from bricksmith.tasks import StabilityMonitor, Task

MONTHS = ("2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06")
CHANNELS = ("web", "web", "shop", "app")


def sales_rows():
    """Return identical months, except a shifted last one (new amounts and a channel mix change)."""
    rows = []
    for m, month in enumerate(MONTHS):
        shifted = m == len(MONTHS) - 1
        for i in range(160):
            amount = 0.0 if i % 5 == 0 else float(10 + (i * 7) % 90) + (60.0 if shifted else 0.0)
            channel = "app" if shifted and i % 2 else CHANNELS[i % len(CHANNELS)]
            rows.append((m * 1000 + i, month, channel, amount, i % 3 == 0))
    return rows


class SalesMonthly(StabilityMonitor, Task):
    """Synthetic monthly sales; the stability views are created for the app's reads."""

    operations = ("overwrite",)
    stability_period = "month"
    stability_exclude = ("sale_id",)
    stability_segments = ("channel",)
    stability_baseline = {"kind": "fixed", "start": "2026-01", "end": "2026-03"}
    stability_limits = {"volume_change": {"green": 0.1, "red": 0.3, "direction": "both"}}
    stability_persistence = {"yellow": 2, "red": 1}
    stability_views = True

    def run(self, ctx):
        ddl = "sale_id INT, month STRING, channel STRING, amount DOUBLE, promoted BOOLEAN"
        ctx.write("sales_monthly", ctx.io.spark.createDataFrame(sales_rows(), ddl))

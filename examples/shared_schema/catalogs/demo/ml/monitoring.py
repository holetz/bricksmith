"""Monitoring tasks beside the feature and model tasks of this schema (same graph, same runner).

The prediction table is a declared synthetic stand-in: monitoring reads score, label, segment and time columns,
never a model API, so any task that writes such a table can replace ``monitor_predictions``. The stored
tables are ``MergeTable`` tasks keyed like ``bricksmith.monitor.persist``; evaluations and alerts are two tasks
over the same deterministic evaluation.
"""

from bricksmith.monitor import load_reference, measurement_rows, reference_row, to_frame
from bricksmith.monitor.persist import evaluate_stored, table_rows
from bricksmith.monitor.spark import fit_spark, measure_spark
from bricksmith.tasks import MergeTable, Task

JAN = {"column": "snapshot_date", "start": "2026-01-01", "end": "2026-02-01"}
MARCH = {"column": "snapshot_date", "start": "2026-03-01", "end": "2026-04-01"}
PLANS = ("basic", "pro", "pro", "basic", "pro", "basic", "basic", "pro")
JAN_SCORES = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8)
JAN_LABELS = (0, 0, 0, 1, 0, 1, 1, 1)
MAR_SCORES = (0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95, 0.99)
MAR_LABELS = (0, 1, 0, 1, None, None, None, None)  # the last four labels have not matured yet
SCORE_RULES = [
    {"name": "score_drift", "metric": "psi", "op": ">", "threshold": 0.25, "severity": "critical", "min_count": 4},
    {"name": "weak_ranking", "metric": "auc", "op": "<", "threshold": 0.6, "severity": "warning", "min_count": 4},
    {"name": "auc_trend", "metric": "auc", "op": "<", "threshold": 0.5, "severity": "info", "min_history": 2},
]
FEATURE_RULES = [{"name": "feature_drift", "metric": "csi", "op": ">", "threshold": 0.25, "severity": "warning"}]


class MonitorPredictions(Task):
    """Synthetic prediction table: one score per customer and snapshot, labels only once they have matured."""

    operations = ("overwrite",)

    def run(self, ctx):
        rows = []
        for day, scores, labels in (("2026-01-31", JAN_SCORES, JAN_LABELS), ("2026-03-31", MAR_SCORES, MAR_LABELS)):
            rows += [(i + 1, day, s, y, PLANS[i]) for i, (s, y) in enumerate(zip(scores, labels, strict=True))]
        ddl = "customer_id INT, snapshot_date STRING, score DOUBLE, churned INT, plan STRING"
        ctx.write("monitor_predictions", ctx.io.spark.createDataFrame(rows, ddl))


class MonitorReferences(MergeTable):
    """Fit and version the references: feature distributions and the model score with its labels."""

    keys = ("reference", "version")
    schema = {
        "reference": "string", "version": "int", "fingerprint": "string", "fit_source": "string",
        "fit_rows": "bigint", "body": "string",
    }  # fmt: skip

    def build(self, ctx):
        features = fit_spark(
            ctx.read("customer_features"),
            {"age": {"bins": 4}, "spend": {"bins": 4}, "plan": {"type": "categorical"}},
            name="customer_features", version=1, time="feature_time", fit_source="customer_features",
            fit_window={**JAN, "column": "feature_time"}, alert_policy=FEATURE_RULES,
            evaluation_window={**MARCH, "column": "feature_time"},
        )  # fmt: skip
        scores = fit_spark(
            ctx.read("monitor_predictions"),
            {"score": {"edges": [0, 0.25, 0.5, 0.75, 1.0]}},
            name="churn_scores", version=1, score="score", label="churned", segment="plan", time="snapshot_date",
            fit_source="monitor_predictions", fit_window=JAN, alert_policy=SCORE_RULES, evaluation_window=MARCH,
        )  # fmt: skip
        return to_frame(ctx.io.spark, "references", [reference_row(features), reference_row(scores)])


class MonitorMeasurements(MergeTable):
    """Compare the evaluation window of each reference with its fitted bins; bins are never refit here."""

    keys = ("reference", "version", "window_start", "window_end", "metric", "subject", "segment")
    schema = {
        "reference": "string", "version": "int", "window_start": "string", "window_end": "string",
        "metric": "string", "subject": "string", "segment": "string", "value": "double", "status": "string",
        "reason": "string", "count": "bigint", "detail": "string",
    }  # fmt: skip

    def build(self, ctx):
        stored = table_rows(ctx.read("monitor_references"))
        rows = []
        for name, source in (
            ("customer_features", ctx.read("customer_features")),
            ("churn_scores", ctx.read("monitor_predictions")),
        ):
            reference = load_reference(stored, name)
            window = {
                "column": reference.evaluation_window["column"],
                **{k: reference.evaluation_window[k] for k in ("start", "end")},
            }
            rows += measurement_rows(reference, window, measure_spark(reference, source, window))
        return to_frame(ctx.io.spark, "measurements", rows)


def evaluated(ctx, kind):
    """Evaluate each reference's alert policy on the stored measurements; ``kind`` picks evaluations or alerts."""
    stored = table_rows(ctx.read("monitor_references"))
    measurements = table_rows(ctx.read("monitor_measurements"))
    found = {"evaluations": [], "alerts": []}
    for name in ("customer_features", "churn_scores"):
        evaluations, fired = evaluate_stored(load_reference(stored, name), measurements)
        found["evaluations"] += evaluations
        found["alerts"] += fired
    return to_frame(ctx.io.spark, kind, found[kind])


class RuleTable(MergeTable):
    """Project base: one row per rule of a reference window, merged on that key; empty runs are allowed.

    ``abstract = True`` keeps the base out of the graph; each subclass inherits the attributes and adds its own.
    """

    abstract = True
    keys = ("reference", "version", "window_start", "window_end", "rule", "metric", "subject", "segment")
    on_empty = "allow_empty"


class MonitorEvaluations(RuleTable):
    """Persist every rule state of every reference."""

    schema = {
        "reference": "string", "version": "int", "window_start": "string", "window_end": "string",
        "rule": "string", "metric": "string", "subject": "string", "segment": "string", "state": "string",
        "value": "double", "threshold": "double", "severity": "string", "op": "string", "reason": "string",
        "count": "bigint", "history": "bigint",
    }  # fmt: skip

    def build(self, ctx):
        return evaluated(ctx, "evaluations")


class MonitorAlerts(RuleTable):
    """Persist the alerts the rules fired."""

    schema = {
        "reference": "string", "version": "int", "window_start": "string", "window_end": "string",
        "rule": "string", "metric": "string", "subject": "string", "segment": "string", "severity": "string",
        "kind": "string", "error_class": "string", "dedup_key": "string", "message": "string",
        "details": "string", "occurred_at": "string",
    }  # fmt: skip

    def build(self, ctx):
        return evaluated(ctx, "alerts")

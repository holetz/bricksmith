"""Monitor mixins: data stability and model monitoring declared on the task that writes the monitored output.

Standard library only. A mixin adds typed attributes beside a kind base (``class Sales(StabilityMonitor,
OverwriteTable)``, or ``class Scores(ModelMonitor, Task)``) and never sets the kind. Each attribute is a
declaration key prefixed with the mixin's name (``stability_period`` is the stability ``period``); the set
ones travel as ``options["stability"]`` or ``options["model_monitoring"]``, which the plan validates and
the runner checks after a successful run (a gate may fail the task and block its dependents).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from bricksmith.tasks.base import Task

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


class StabilityMonitor(Task, builtin=True, mixin=True):
    """Profile the written output per ``stability_period`` and judge it against a baseline after each run.

    Every key of the stability declaration is an attribute prefixed ``stability_`` (``stability_period``,
    ``stability_exclude``, ``stability_baseline``, ``stability_gate``, ...); ``stability_period`` is
    required and ``stability_output`` picks one output of a task with several.
    """

    mixin_key = "stability"
    mixin_prefix = "stability_"
    mixin_fields = (
        "stability_auto_columns",
        "stability_baseline",
        "stability_cadence",
        "stability_column_limits",
        "stability_columns",
        "stability_criticality",
        "stability_dataset",
        "stability_distinct",
        "stability_domain",
        "stability_epsilon",
        "stability_exclude",
        "stability_expected_by",
        "stability_fit_periods",
        "stability_gate",
        "stability_history",
        "stability_history_periods",
        "stability_inference",
        "stability_keys",
        "stability_limits",
        "stability_max_periods",
        "stability_max_segments",
        "stability_min_rows",
        "stability_min_rows_per_bin",
        "stability_noise",
        "stability_notify",
        "stability_output",
        "stability_owner",
        "stability_period",
        "stability_persistence",
        "stability_prefix",
        "stability_psi_limits",
        "stability_psi_smoothing",
        "stability_refresh_periods",
        "stability_revision",
        "stability_rules",
        "stability_scope",
        "stability_segments",
        "stability_serving",
        "stability_serving_sync",
        "stability_settings",
        "stability_settle_days",
        "stability_settle_periods",
        "stability_suppress_downstream",
        "stability_trend",
        "stability_trend_directions",
        "stability_trend_metrics",
        "stability_views",
        "stability_weight",
    )

    stability_auto_columns: ClassVar[object] = None
    stability_baseline: ClassVar[object] = None
    stability_cadence: ClassVar[object] = None
    stability_column_limits: ClassVar[Mapping[str, object] | None] = None
    stability_columns: ClassVar[object] = None
    stability_criticality: ClassVar[str | None] = None
    stability_dataset: ClassVar[str | None] = None
    stability_distinct: ClassVar[Sequence[str] | None] = None
    stability_domain: ClassVar[str | None] = None
    stability_epsilon: ClassVar[float | None] = None
    stability_exclude: ClassVar[Sequence[str] | None] = None
    stability_expected_by: ClassVar[int | None] = None
    stability_fit_periods: ClassVar[int | None] = None
    stability_gate: ClassVar[Mapping[str, object] | None] = None
    stability_history: ClassVar[object] = None
    stability_history_periods: ClassVar[int | None] = None
    stability_inference: ClassVar[object] = None
    stability_keys: ClassVar[Sequence[str] | None] = None
    stability_limits: ClassVar[Mapping[str, object] | None] = None
    stability_max_periods: ClassVar[int | None] = None
    stability_max_segments: ClassVar[int | None] = None
    stability_min_rows: ClassVar[int | None] = None
    stability_min_rows_per_bin: ClassVar[int | None] = None
    stability_noise: ClassVar[object] = None
    stability_notify: ClassVar[object] = None
    stability_output: ClassVar[str | None] = None
    stability_owner: ClassVar[str | None] = None
    stability_period: ClassVar[str | None] = None
    stability_persistence: ClassVar[Mapping[str, object] | None] = None
    stability_prefix: ClassVar[str | None] = None
    stability_psi_limits: ClassVar[str | None] = None
    stability_psi_smoothing: ClassVar[str | None] = None
    stability_refresh_periods: ClassVar[int | None] = None
    stability_revision: ClassVar[object] = None
    stability_rules: ClassVar[object] = None
    stability_scope: ClassVar[str | None] = None
    stability_segments: ClassVar[object] = None
    stability_serving: ClassVar[bool | None] = None
    stability_serving_sync: ClassVar[Sequence[str] | None] = None
    stability_settings: ClassVar[Mapping[str, object] | None] = None
    stability_settle_days: ClassVar[int | None] = None
    stability_settle_periods: ClassVar[int | None] = None
    stability_suppress_downstream: ClassVar[bool | None] = None
    stability_trend: ClassVar[object] = None
    stability_trend_directions: ClassVar[Mapping[str, object] | None] = None
    stability_trend_metrics: ClassVar[Sequence[str] | None] = None
    stability_views: ClassVar[object] = None
    stability_weight: ClassVar[str | None] = None


class ModelMonitor(Task, builtin=True, mixin=True):
    """Measure a scored output's stability, discrimination and calibration per ``monitoring_period``.

    Every key of the model monitoring declaration is an attribute prefixed ``monitoring_``
    (``monitoring_model``, ``monitoring_period``, ``monitoring_score``, ``monitoring_references``, ...).
    """

    mixin_key = "model_monitoring"
    mixin_prefix = "monitoring_"
    mixin_fields = (
        "monitoring_calibration_bins",
        "monitoring_control_min_points",
        "monitoring_credit",
        "monitoring_critical_fields",
        "monitoring_epsilon",
        "monitoring_feature_binning",
        "monitoring_features",
        "monitoring_gate",
        "monitoring_grade",
        "monitoring_label",
        "monitoring_label_lag",
        "monitoring_lags",
        "monitoring_limits",
        "monitoring_max_periods",
        "monitoring_metrics",
        "monitoring_min_rows",
        "monitoring_min_rows_per_bin",
        "monitoring_model",
        "monitoring_model_version",
        "monitoring_model_version_column",
        "monitoring_output",
        "monitoring_period",
        "monitoring_persistence",
        "monitoring_prefix",
        "monitoring_psi_limits",
        "monitoring_psi_smoothing",
        "monitoring_references",
        "monitoring_rules",
        "monitoring_sample",
        "monitoring_scope",
        "monitoring_score",
        "monitoring_score_bins",
        "monitoring_segment",
        "monitoring_serving",
        "monitoring_serving_sync",
        "monitoring_settings",
        "monitoring_trend",
        "monitoring_trend_metrics",
        "monitoring_views",
    )

    monitoring_calibration_bins: ClassVar[object] = None
    monitoring_control_min_points: ClassVar[int | None] = None
    monitoring_credit: ClassVar[Mapping[str, object] | None] = None
    monitoring_critical_fields: ClassVar[Sequence[str] | None] = None
    monitoring_epsilon: ClassVar[float | None] = None
    monitoring_feature_binning: ClassVar[Mapping[str, object] | None] = None
    monitoring_features: ClassVar[Sequence[str] | None] = None
    monitoring_gate: ClassVar[Mapping[str, object] | None] = None
    monitoring_grade: ClassVar[str | None] = None
    monitoring_label: ClassVar[str | None] = None
    monitoring_label_lag: ClassVar[object] = None
    monitoring_lags: ClassVar[object] = None
    monitoring_limits: ClassVar[Mapping[str, object] | None] = None
    monitoring_max_periods: ClassVar[int | None] = None
    monitoring_metrics: ClassVar[Sequence[str] | None] = None
    monitoring_min_rows: ClassVar[int | None] = None
    monitoring_min_rows_per_bin: ClassVar[int | None] = None
    monitoring_model: ClassVar[str | None] = None
    monitoring_model_version: ClassVar[str | None] = None
    monitoring_model_version_column: ClassVar[str | None] = None
    monitoring_output: ClassVar[str | None] = None
    monitoring_period: ClassVar[str | None] = None
    monitoring_persistence: ClassVar[Mapping[str, object] | None] = None
    monitoring_prefix: ClassVar[str | None] = None
    monitoring_psi_limits: ClassVar[str | None] = None
    monitoring_psi_smoothing: ClassVar[str | None] = None
    monitoring_references: ClassVar[Mapping[str, object] | None] = None
    monitoring_rules: ClassVar[object] = None
    monitoring_sample: ClassVar[str | None] = None
    monitoring_scope: ClassVar[str | None] = None
    monitoring_score: ClassVar[str | None] = None
    monitoring_score_bins: ClassVar[object] = None
    monitoring_segment: ClassVar[object] = None
    monitoring_serving: ClassVar[bool | None] = None
    monitoring_serving_sync: ClassVar[Sequence[str] | None] = None
    monitoring_settings: ClassVar[Mapping[str, object] | None] = None
    monitoring_trend: ClassVar[object] = None
    monitoring_trend_metrics: ClassVar[Sequence[str] | None] = None
    monitoring_views: ClassVar[bool | None] = None

"""Declarative windowed feature engineering over periodic history.

Declare source columns x windows (in periods, counted from the current closing) x aggregates from the documented
catalog, plus ratios, differences and category counts; every output gets a typed name
(``<column>_<aggregate>_<window>p``). Engines compute the same values: a numpy reference over rows, a compiled JVM
kernel (the default on Spark), native Spark expressions (its recorded fallback) and an Arrow engine on request.
numpy, pyarrow and pyspark load only where an engine uses them: ``compute_rows`` (numpy) and ``compute_features``
(Spark) are resolved on first use.
"""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.features.catalog import CATALOG, FAMILIES, Aggregate, aggregate
    from bricksmith.features.engine import compute_rows
    from bricksmith.features.engines import compute_features
    from bricksmith.features.errors import FeatureError, PointInTimeError, UnsupportedAggregateError
    from bricksmith.features.spec import (
        CategoricalCount,
        Difference,
        FeatureSpec,
        Output,
        Ratio,
        WindowFeature,
        feature_name,
        parse_spec,
    )

__all__ = [
    "CATALOG",
    "FAMILIES",
    "Aggregate",
    "CategoricalCount",
    "Difference",
    "FeatureError",
    "FeatureSpec",
    "Output",
    "PointInTimeError",
    "Ratio",
    "UnsupportedAggregateError",
    "WindowFeature",
    "aggregate",
    "compute_features",
    "compute_rows",
    "feature_name",
    "parse_spec",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "Aggregate": ".catalog",
        "CATALOG": ".catalog",
        "CategoricalCount": ".spec",
        "Difference": ".spec",
        "FAMILIES": ".catalog",
        "FeatureError": ".errors",
        "FeatureSpec": ".spec",
        "Output": ".spec",
        "PointInTimeError": ".errors",
        "Ratio": ".spec",
        "UnsupportedAggregateError": ".errors",
        "WindowFeature": ".spec",
        "aggregate": ".catalog",
        "compute_features": ".engines",
        "compute_rows": ".engine",
        "feature_name": ".spec",
        "parse_spec": ".spec",
    },
)

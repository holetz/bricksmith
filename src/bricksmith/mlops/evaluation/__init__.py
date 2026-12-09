"""Model evaluation: discrimination, stability and calibration of every sample against the reference sample.

``evaluate`` measures each sample (train, test, out-of-time, ...) and each closing with the shared monitor core
(KS, AUC, Gini, PSI of the score, CSI of the selected features, Brier, ECE) and adds the per-grade calibration
table with its inversions. Importing this package loads only the standard library; Spark and MLflow load where
they are used.
"""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.mlops.evaluation.config import (
        DECREASING,
        INCREASING,
        METADATA_KEY,
        EvaluationConfig,
        EvaluationError,
        parse_config,
    )
    from bricksmith.mlops.evaluation.engine import GRADE_PSI, INVERSIONS, WHOLE, EvaluationResult, evaluate
    from bricksmith.mlops.evaluation.tables import table_rows, to_frame, write_options
    from bricksmith.mlops.evaluation.tracking import log_evaluation

__all__ = [
    "DECREASING",
    "GRADE_PSI",
    "INCREASING",
    "INVERSIONS",
    "METADATA_KEY",
    "WHOLE",
    "EvaluationConfig",
    "EvaluationError",
    "EvaluationResult",
    "evaluate",
    "log_evaluation",
    "parse_config",
    "table_rows",
    "to_frame",
    "write_options",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "DECREASING": ".config",
        "EvaluationConfig": ".config",
        "EvaluationError": ".config",
        "EvaluationResult": ".engine",
        "GRADE_PSI": ".engine",
        "INCREASING": ".config",
        "INVERSIONS": ".engine",
        "METADATA_KEY": ".config",
        "WHOLE": ".engine",
        "evaluate": ".engine",
        "log_evaluation": ".tracking",
        "parse_config": ".config",
        "table_rows": ".tables",
        "to_frame": ".tables",
        "write_options": ".tables",
    },
)

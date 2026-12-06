"""MLflow ``python_function`` loader for a saved ``logit`` model.

``LogitAdapter.save`` ships a copy of this file as the model's code and names it as the flavor's
``loader_module``, so ``mlflow.pyfunc.load_model`` and ``mlflow.pyfunc.spark_udf`` score a registered logit version
where bricksmith is not installed. It therefore imports nothing from bricksmith: only the standard library, numpy
and pandas. The flavor's data file is the adapter's ``logit_model.json`` (terms, estimates, features).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_CLIP = 500.0


class LogitPyfuncModel:
    """Scores a pandas frame with the saved coefficients: ``score`` (positive-class probability) and ``prediction``."""

    def __init__(self, features: list[str], estimates: list[float]) -> None:
        """Keep the feature order and the estimates (intercept first)."""
        if len(estimates) != len(features) + 1:
            msg = f"the logit model has {len(estimates)} estimates for {len(features)} features plus an intercept"
            raise ValueError(msg)
        self.features = features
        self.estimates = estimates

    def predict(self, model_input: Any, params: dict[str, Any] | None = None) -> Any:  # noqa: ANN401, ARG002 - pandas frames; MLflow passes params
        """Return a frame with ``score`` (float) and ``prediction`` (``score >= 0.5`` as int) per input row."""
        import numpy as np  # noqa: PLC0415
        import pandas as pd  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

        frame = model_input if isinstance(model_input, pd.DataFrame) else pd.DataFrame(model_input)
        missing = [n for n in self.features if n not in frame.columns]
        if missing:
            msg = f"the input lacks features: {', '.join(missing)}"
            raise ValueError(msg)
        nulls = [n for n in self.features if bool(frame[n].isna().to_numpy().any())]
        if nulls:
            msg = f"the input has null features: {', '.join(nulls)}"
            raise ValueError(msg)
        x = frame[self.features].astype(float).to_numpy()
        beta = np.array(self.estimates, dtype=float)
        eta = np.clip(beta[0] + x @ beta[1:], -_CLIP, _CLIP)
        score = 1.0 / (1.0 + np.exp(-eta))
        return pd.DataFrame(
            {"score": score.astype("float64"), "prediction": (score >= 0.5).astype("int64")},  # noqa: PLR2004
            index=frame.index,
        )


def load_pyfunc(data_path: str) -> LogitPyfuncModel:
    """Read the saved parameter file into a scoring model."""
    data = json.loads(Path(data_path).read_text(encoding="utf-8"))
    return LogitPyfuncModel([f["name"] for f in data["features"]], [float(v) for v in data["estimates"]])


#: The entry point MLflow calls on a ``loader_module``.
_load_pyfunc = load_pyfunc

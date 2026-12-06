"""The ``logit`` adapter: a binomial GLM with logit link and a coefficient table.

The fit is Newton-Raphson (iteratively reweighted least squares) on numpy, installed by the ``glm`` extra. Inference
is Wald: standard errors from the inverse Fisher information, two-sided normal p-values and confidence intervals.
The saved artifact holds the parameters (``logit_model.json``) and the coefficient table (``coefficients.csv``), so
a training run logs the table with the model. With mlflow installed the artifact is also an MLflow ``python_function``
model (loader :mod:`bricksmith.mlops.logit_pyfunc`, with a signature), so a version registers and scores through
``mlflow.pyfunc``. numpy and mlflow are imported inside the functions that use them.
"""

from __future__ import annotations

import csv
import importlib.util
import json
import math
import tempfile
from dataclasses import dataclass
from pathlib import Path
from statistics import NormalDist
from typing import TYPE_CHECKING, Any

from bricksmith.mlops.adapter import binary_metrics, check_feature_rows, contract_of
from bricksmith.mlops.errors import ModelError
from bricksmith.mlops.meta import capture_runtime

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.mlops.adapter import Contract
    from bricksmith.mlops.spec import ModelSpec

PARAMS_FILE = "logit_model.json"
TABLE_FILE = "coefficients.csv"
INTERCEPT = "(intercept)"
TABLE_COLUMNS: tuple[str, ...] = ("term", "estimate", "std_error", "z", "p_value", "ci_lower", "ci_upper")
_DEFAULTS: dict[str, float] = {"max_iter": 100, "tol": 1e-8, "alpha": 0.05}
_DIVERGED = 30.0  # a linear predictor beyond this (p within 1e-13 of 0 or 1) means separated data


@dataclass(frozen=True)
class LogitModel:
    """A fitted logit model: terms (intercept first), estimates, their covariance and the fit facts."""

    terms: tuple[str, ...]
    estimates: tuple[float, ...]
    covariance: tuple[tuple[float, ...], ...]
    alpha: float
    iterations: int
    log_likelihood: float
    rows: int

    def coefficient_table(self) -> list[dict[str, Any]]:
        """Return one row per term: estimate, standard error, Wald z, two-sided p-value and the CI bounds."""
        quantile = NormalDist().inv_cdf(1 - self.alpha / 2)
        table: list[dict[str, Any]] = []
        for index, (term, estimate) in enumerate(zip(self.terms, self.estimates, strict=True)):
            error = math.sqrt(self.covariance[index][index])
            z = estimate / error
            table.append(
                {
                    "term": term,
                    "estimate": estimate,
                    "std_error": error,
                    "z": z,
                    "p_value": math.erfc(abs(z) / math.sqrt(2)),
                    "ci_lower": estimate - quantile * error,
                    "ci_upper": estimate + quantile * error,
                }
            )
        return table

    def to_dict(self) -> dict[str, Any]:
        """Return the plain form written to ``logit_model.json``."""
        return {
            "terms": list(self.terms),
            "estimates": list(self.estimates),
            "covariance": [list(row) for row in self.covariance],
            "alpha": self.alpha,
            "iterations": self.iterations,
            "log_likelihood": self.log_likelihood,
            "rows": self.rows,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LogitModel:
        """Rebuild a model from :meth:`to_dict`."""
        return cls(
            terms=tuple(data["terms"]),
            estimates=tuple(float(v) for v in data["estimates"]),
            covariance=tuple(tuple(float(v) for v in row) for row in data["covariance"]),
            alpha=float(data["alpha"]),
            iterations=int(data["iterations"]),
            log_likelihood=float(data["log_likelihood"]),
            rows=int(data["rows"]),
        )


def _design(features: Contract, rows: Sequence[Mapping[str, Any]]) -> Any:  # noqa: ANN401 - numpy array
    """Return the design matrix: an intercept column, then the features in contract order (booleans as 0/1)."""
    import numpy as np  # noqa: PLC0415

    check_feature_rows(features, rows, adapter="logit")
    names = [n for n, _ in features]
    matrix = [[1.0, *(float(r[n]) for n in names)] for r in rows]
    return np.array(matrix, dtype=float).reshape(len(rows), len(names) + 1)


def _sigmoid(eta: Any) -> Any:  # noqa: ANN401 - numpy array
    import numpy as np  # noqa: PLC0415

    return 1.0 / (1.0 + np.exp(-np.clip(eta, -500, 500)))


def _parameters(params: Mapping[str, Any]) -> dict[str, float]:
    unknown = set(params) - set(_DEFAULTS)
    if unknown:
        msg = f"unsupported logit parameters: {', '.join(sorted(unknown))}; allowed: {', '.join(sorted(_DEFAULTS))}"
        raise ModelError(msg)
    merged = {**_DEFAULTS, **{k: float(v) for k, v in params.items()}}
    if not 0 < merged["alpha"] < 1:
        msg = f"alpha must be between 0 and 1; got {merged['alpha']}"
        raise ModelError(msg)
    return merged


def fit_logit(terms: Sequence[str], x: Any, y: Any, params: Mapping[str, Any]) -> LogitModel:  # noqa: ANN401
    """Fit by Newton-Raphson from zero; refuse separated, collinear or non-converging data."""
    import numpy as np  # noqa: PLC0415

    settings = _parameters(params)
    beta = np.zeros(x.shape[1])
    iterations = 0
    for iterations in range(1, int(settings["max_iter"]) + 1):  # noqa: B007 - the count is recorded
        p = _sigmoid(x @ beta)
        information = x.T @ (x * (p * (1 - p))[:, None])
        try:
            step = np.linalg.solve(information, x.T @ (y - p))
        except np.linalg.LinAlgError as exc:
            msg = "the logit fit has a singular information matrix; the features are collinear or constant"
            raise ModelError(msg) from exc
        beta = beta + step
        if not np.all(np.isfinite(beta)) or np.max(np.abs(x @ beta)) > _DIVERGED:
            msg = "the logit fit diverged; the data are (quasi-)separated by the features"
            raise ModelError(msg)
        if np.max(np.abs(step)) < settings["tol"]:
            break
    else:
        msg = f"the logit fit did not converge in {int(settings['max_iter'])} iterations"
        raise ModelError(msg)
    p = _sigmoid(x @ beta)
    information = x.T @ (x * (p * (1 - p))[:, None])
    try:
        covariance = np.linalg.inv(information)
    except np.linalg.LinAlgError as exc:
        msg = "the logit fit has a singular information matrix; the features are collinear or constant"
        raise ModelError(msg) from exc
    if not np.all(np.isfinite(covariance)) or np.any(np.diag(covariance) <= 0):
        msg = "the logit fit has no finite standard errors; the features are collinear or constant"
        raise ModelError(msg)
    eps = 1e-15
    loglik = float(np.sum(y * np.log(np.clip(p, eps, 1)) + (1 - y) * np.log(np.clip(1 - p, eps, 1))))
    return LogitModel(
        terms=tuple(terms),
        estimates=tuple(float(v) for v in beta),
        covariance=tuple(tuple(float(v) for v in row) for row in covariance),
        alpha=settings["alpha"],
        iterations=iterations,
        log_likelihood=loglik,
        rows=int(x.shape[0]),
    )


class LogitAdapter:
    """Binomial GLM with logit link on numpy; its artifact carries the coefficient table."""

    name = "logit"

    def train(self, spec: ModelSpec, rows: Sequence[Mapping[str, Any]], params: Mapping[str, Any]) -> object:
        """Fit with an intercept; the labels must contain both classes."""
        import numpy as np  # noqa: PLC0415

        labels = [int(r[spec.label.name]) for r in rows]
        if set(labels) != {0, 1}:
            msg = f"training needs both classes of {spec.label.name}; got {sorted(set(labels))}"
            raise ModelError(msg)
        features = contract_of(spec)
        terms = (INTERCEPT, *(n for n, _ in features))
        return fit_logit(terms, _design(features, rows), np.array(labels, dtype=float), params)

    def evaluate(
        self, model: object, features: Contract, label: str, rows: Sequence[Mapping[str, Any]]
    ) -> dict[str, float | None]:
        """Return accuracy, ROC AUC (None with one class), log loss and the positive rate."""
        return binary_metrics([int(r[label]) for r in rows], self.predict(model, features, rows))

    def predict(self, model: object, features: Contract, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Return the positive-class probability and the 0.5-threshold class for each row."""
        import numpy as np  # noqa: PLC0415

        if not rows:
            return []
        fitted = _fitted(model)
        scores = _sigmoid(_design(features, rows) @ np.array(fitted.estimates))
        return [{"score": float(s), "prediction": int(s >= 0.5)} for s in scores]  # noqa: PLR2004

    def save(self, model: object, path: Path, features: Contract, rows: Sequence[Mapping[str, Any]]) -> None:
        """Write the parameters and the coefficient table into the directory ``path``.

        With mlflow installed the directory is also an MLflow ``python_function`` model (``rows`` give the signature
        example), so a registered version carries a signature and scores through ``mlflow.pyfunc``.
        """
        fitted = _fitted(model)
        payload = {**fitted.to_dict(), "features": [{"name": n, "type": t} for n, t in features]}
        text = json.dumps(payload, indent=2, sort_keys=True)
        if importlib.util.find_spec("mlflow") is not None:
            _save_pyfunc(path, text, features, rows)
        path.mkdir(parents=True, exist_ok=True)
        (path / PARAMS_FILE).write_text(text, encoding="utf-8")
        with (path / TABLE_FILE).open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=TABLE_COLUMNS, lineterminator="\n")
            writer.writeheader()
            writer.writerows(fitted.coefficient_table())

    def load(self, path: Path) -> object:
        """Load a model written by :meth:`save`."""
        return LogitModel.from_dict(json.loads((path / PARAMS_FILE).read_text(encoding="utf-8")))

    def dependencies(self) -> dict[str, str]:
        """Return interpreter and library versions."""
        return capture_runtime()


def _save_pyfunc(path: Path, params: str, features: Contract, rows: Sequence[Mapping[str, Any]]) -> None:
    """Write the ``python_function`` flavor: the loader module as code, ``params`` as data, an inferred signature."""
    from importlib import metadata  # noqa: PLC0415

    import mlflow.pyfunc  # noqa: PLC0415  # pyright: ignore[reportMissingImports]
    from mlflow.models import infer_signature  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    from bricksmith.mlops import logit_pyfunc  # noqa: PLC0415
    from bricksmith.mlops.adapter import feature_frame, isolated_model_environment  # noqa: PLC0415

    sample = feature_frame(features, rows[:5])
    with tempfile.TemporaryDirectory(prefix="bricksmith-logit-") as tmp, isolated_model_environment():
        data = Path(tmp) / PARAMS_FILE
        data.write_text(params, encoding="utf-8")
        output = logit_pyfunc.load_pyfunc(str(data)).predict(sample)
        mlflow.pyfunc.save_model(
            str(path),
            loader_module=logit_pyfunc.__name__.rsplit(".", 1)[-1],
            code_paths=[logit_pyfunc.__file__],
            data_path=str(data),
            signature=infer_signature(sample, output),
            pip_requirements=[f"{n}=={metadata.version(n)}" for n in ("mlflow", "numpy", "pandas")],
        )


def _fitted(model: object) -> LogitModel:
    if not isinstance(model, LogitModel):
        msg = f"the logit adapter needs a LogitModel, got {type(model).__name__}"
        raise ModelError(msg)
    return model

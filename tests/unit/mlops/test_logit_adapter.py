"""The ``logit`` adapter on synthetic data: recovered coefficients, Wald inference, protocol round trip, refusals."""

from __future__ import annotations

import csv
import math
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.mlops import parse_spec
from bricksmith.mlops.adapter import ModelAdapter, contract_of, get_adapter
from bricksmith.mlops.errors import FeatureContractError, ModelError
from bricksmith.mlops.glm import INTERCEPT, PARAMS_FILE, TABLE_COLUMNS, TABLE_FILE, LogitModel
from bricksmith.mlops.training import train_model
from tests.unit.mlops.test_models import make_store

if TYPE_CHECKING:
    from pathlib import Path

np = pytest.importorskip("numpy")

TRUE = {INTERCEPT: -0.5, "x1": 1.2, "x2": -0.8, "noise": 0.0}
SPEC = parse_spec(
    {
        "model": "synthetic_logit",
        "reference_date": "2026-06-30",
        "columns": {"key": ["id"], "snapshot": "snapshot_date", "feature_time": "feature_time"},
        "features": [
            {"name": "x1", "type": "double"},
            {"name": "x2", "type": "double"},
            {"name": "noise", "type": "double"},
            {"name": "flag", "type": "boolean"},
        ],
        "label": {"name": "y", "type": "int", "maturity_days": 30},
        "split": {"train_until": "2026-02-28", "evaluation_from": "2026-03-15"},
    }
)


def synthetic_rows(n: int = 4000, seed: int = 7) -> list[dict[str, Any]]:
    """Rows drawn from the known logit model ``TRUE`` (``flag`` is a fair coin with a 0.4 effect)."""
    rng = np.random.default_rng(seed)
    x1, x2, noise = rng.normal(size=n), rng.normal(size=n), rng.normal(size=n)
    flag = rng.random(n) < 0.5
    eta = TRUE[INTERCEPT] + TRUE["x1"] * x1 + TRUE["x2"] * x2 + 0.4 * flag
    y = rng.random(n) < 1 / (1 + np.exp(-eta))
    rows = []
    for i in range(n):
        split = "train" if i < n * 3 // 4 else "evaluation"
        day, label_day = ("2026-01-31", "2026-03-02") if split == "train" else ("2026-03-31", "2026-04-30")
        rows.append({
            "id": i, "snapshot_date": day, "feature_time": day, "label_time": label_day, "split": split,
            "x1": float(x1[i]), "x2": float(x2[i]), "noise": float(noise[i]), "flag": bool(flag[i]), "y": int(y[i]),
        })  # fmt: skip
    return rows


@pytest.fixture(scope="module")
def logit_adapter_fitted() -> tuple[LogitModel, list[dict[str, Any]]]:
    rows = synthetic_rows()
    model = get_adapter("logit").train(SPEC, rows, {})
    assert isinstance(model, LogitModel)
    return model, rows


def test_the_fit_recovers_the_true_coefficients_with_wald_inference(
    logit_adapter_fitted: tuple[LogitModel, list],
) -> None:
    model, _ = logit_adapter_fitted
    table = {row["term"]: row for row in model.coefficient_table()}
    assert list(table) == [INTERCEPT, "x1", "x2", "noise", "flag"]
    for term, truth in {**TRUE, "flag": 0.4}.items():
        row = table[term]
        assert abs(row["estimate"] - truth) < 3 * row["std_error"], term
        assert row["ci_lower"] < truth < row["ci_upper"], term
        assert row["z"] == pytest.approx(row["estimate"] / row["std_error"])
        assert row["ci_upper"] - row["estimate"] == pytest.approx(1.959964 * row["std_error"], rel=1e-6)
    assert table["x1"]["p_value"] < 1e-6 and table["x2"]["p_value"] < 1e-6  # noqa: PT018
    assert table["noise"]["p_value"] > 0.01


def test_estimates_solve_the_score_equation_and_errors_match_the_fisher_information(
    logit_adapter_fitted: tuple[LogitModel, list],
) -> None:
    model, rows = logit_adapter_fitted
    x = np.array([[1.0, r["x1"], r["x2"], r["noise"], float(r["flag"])] for r in rows])
    y = np.array([r["y"] for r in rows], dtype=float)
    p = 1 / (1 + np.exp(-(x @ np.array(model.estimates))))
    assert np.max(np.abs(x.T @ (y - p))) < 1e-6
    inverse = np.linalg.inv(x.T @ (x * (p * (1 - p))[:, None]))
    errors = [row["std_error"] for row in model.coefficient_table()]
    assert errors == pytest.approx(np.sqrt(np.diag(inverse)).tolist(), rel=1e-6)
    assert model.rows == len(rows) and model.log_likelihood < 0  # noqa: PT018


def test_alpha_sets_the_confidence_level(logit_adapter_fitted: tuple[LogitModel, list]) -> None:
    model, rows = logit_adapter_fitted
    narrow = get_adapter("logit").train(SPEC, rows, {"alpha": 0.5})
    assert isinstance(narrow, LogitModel)
    wide, tight = model.coefficient_table()[1], narrow.coefficient_table()[1]
    assert tight["ci_upper"] - tight["ci_lower"] < wide["ci_upper"] - wide["ci_lower"]
    assert tight["estimate"] == pytest.approx(wide["estimate"])


def test_the_adapter_follows_the_protocol_round_trip(
    logit_adapter_fitted: tuple[LogitModel, list], tmp_path: Path
) -> None:
    model, rows = logit_adapter_fitted
    adapter: ModelAdapter = get_adapter("logit")
    features = contract_of(SPEC)
    metrics = adapter.evaluate(model, features, "y", rows)
    assert set(metrics) == {"accuracy", "auc", "log_loss", "positive_rate", "rows"}
    assert metrics["rows"] == len(rows) and metrics["auc"] is not None and metrics["auc"] > 0.7  # noqa: PT018
    scores = adapter.predict(model, features, rows[:10])
    assert all(set(s) == {"score", "prediction"} and 0 < s["score"] < 1 for s in scores)
    assert all(s["prediction"] == int(s["score"] >= 0.5) for s in scores)
    assert adapter.predict(model, features, []) == []
    adapter.save(model, tmp_path / "m", features, rows)
    loaded = adapter.load(tmp_path / "m")
    assert adapter.predict(loaded, features, rows[:50]) == adapter.predict(model, features, rows[:50])
    assert (tmp_path / "m" / PARAMS_FILE).is_file()
    with (tmp_path / "m" / TABLE_FILE).open(encoding="utf-8") as handle:
        table = list(csv.DictReader(handle))
    assert tuple(table[0]) == TABLE_COLUMNS
    assert [r["term"] for r in table] == [INTERCEPT, "x1", "x2", "noise", "flag"]
    assert float(table[1]["estimate"]) == pytest.approx(model.estimates[1])
    assert {"numpy", "python"} <= set(adapter.dependencies())


def test_a_training_run_logs_the_coefficient_table(tmp_path: Path) -> None:
    store, client = make_store(tmp_path)
    result = train_model(store, get_adapter("logit"), SPEC, synthetic_rows(800), experiment="/exp/logit")
    logged = client.root / result.run_id / "model"
    assert (logged / TABLE_FILE).is_file() and (logged / PARAMS_FILE).is_file()  # noqa: PT018
    assert client.runs[result.run_id].data.tags["bricksmith_adapter"] == "logit"
    assert result.metadata.metrics["evaluation"]["rows"] == 200


def test_refusals(logit_adapter_fitted: tuple[LogitModel, list]) -> None:
    _, rows = logit_adapter_fitted
    adapter = get_adapter("logit")
    features = contract_of(SPEC)
    with pytest.raises(ModelError, match="both classes"):
        adapter.train(SPEC, [{**r, "y": 0} for r in rows[:50]], {})
    with pytest.raises(ModelError, match="unsupported logit parameters"):
        adapter.train(SPEC, rows, {"C": 1.0})
    with pytest.raises(ModelError, match="alpha must be between"):
        adapter.train(SPEC, rows, {"alpha": 1.5})
    with pytest.raises(FeatureContractError, match="null features"):
        adapter.predict(adapter.train(SPEC, rows[:400], {}), features, [{**rows[0], "x1": None}])
    with pytest.raises(FeatureContractError, match="logit adapter supports numeric"):
        adapter.predict(LogitModel((INTERCEPT, "s"), (0.0, 0.0), ((1.0, 0.0), (0.0, 1.0)), 0.05, 1, -1.0, 1),
                        (("s", "string"),), [{"s": "a"}])  # fmt: skip
    separated = [{**r, "y": int(r["x1"] > 0)} for r in rows[:400]]
    with pytest.raises(ModelError, match="separated"):
        adapter.train(SPEC, separated, {})
    collinear = [{**r, "noise": 2 * r["x1"]} for r in rows[:400]]
    with pytest.raises(ModelError, match="collinear"):
        adapter.train(SPEC, collinear, {})
    with pytest.raises(ModelError, match="did not converge"):
        adapter.train(SPEC, rows[:400], {"max_iter": 1})
    with pytest.raises(ModelError, match="needs a LogitModel"):
        adapter.predict(object(), features, rows[:1])


def test_unknown_adapters_name_the_built_ins() -> None:
    with pytest.raises(ModelError, match="built-in: logit, sklearn"):
        get_adapter("probit")
    assert math.isfinite(get_adapter("logit").train(SPEC, synthetic_rows(400), {}).log_likelihood)  # type: ignore[attr-defined]

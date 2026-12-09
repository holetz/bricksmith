"""The ``logit`` artifact as an MLflow ``python_function`` model: flavor, signature, scoring parity, refusals."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest

from bricksmith.mlops import logit_pyfunc
from bricksmith.mlops.adapter import contract_of, get_adapter
from bricksmith.mlops.errors import ModelIncompatibleError
from bricksmith.mlops.glm import PARAMS_FILE, TABLE_FILE, LogitModel
from bricksmith.mlops.store import ModelStore
from bricksmith.mlops.training import load_model, predict_in_subprocess, register_run, train_model
from tests.unit.mlops.test_logit_adapter import SPEC, synthetic_rows
from tests.unit.mlops.test_models import make_store

pytest.importorskip("numpy")
mlflow = pytest.importorskip("mlflow")
pd = pytest.importorskip("pandas")
pyfunc = pytest.importorskip("mlflow.pyfunc")

FEATURES = contract_of(SPEC)
NAMES = [n for n, _ in FEATURES]


@pytest.fixture(scope="module")
def logit_pyfunc_fitted() -> tuple[LogitModel, list[dict[str, Any]]]:
    rows = synthetic_rows(800)
    model = get_adapter("logit").train(SPEC, rows, {})
    assert isinstance(model, LogitModel)
    return model, rows


def frame(rows: list[dict[str, Any]]) -> Any:  # noqa: ANN401 - a pandas frame
    return pd.DataFrame({n: [r[n] for r in rows] for n in NAMES})


def same_scores(got: Any, rows: list[dict[str, Any]], model: LogitModel) -> None:  # noqa: ANN401 - a pandas frame
    expected = get_adapter("logit").predict(model, FEATURES, rows)
    assert list(got.columns) == ["score", "prediction"]
    assert got["score"].tolist() == pytest.approx([e["score"] for e in expected], abs=1e-12)
    assert got["prediction"].tolist() == [e["prediction"] for e in expected]


def test_the_saved_directory_is_a_signed_pyfunc_model(
    logit_pyfunc_fitted: tuple[LogitModel, list], tmp_path: Path
) -> None:
    model, rows = logit_pyfunc_fitted
    get_adapter("logit").save(model, tmp_path / "m", FEATURES, rows)
    info = mlflow.models.Model.load(str(tmp_path / "m"))
    flavor = info.flavors["python_function"]
    assert flavor["loader_module"] == "logit_pyfunc"
    assert (tmp_path / "m" / flavor["code"] / "logit_pyfunc.py").is_file()
    assert (tmp_path / "m" / flavor["data"]).is_file()
    assert (tmp_path / "m" / PARAMS_FILE).is_file() and (tmp_path / "m" / TABLE_FILE).is_file()  # noqa: PT018
    inputs = info.signature.inputs.to_dict()
    assert [(c["name"], c["type"]) for c in inputs] == [
        ("x1", "double"),
        ("x2", "double"),
        ("noise", "double"),
        ("flag", "boolean"),
    ]
    assert [(c["name"], c["type"]) for c in info.signature.outputs.to_dict()] == [
        ("score", "double"),
        ("prediction", "long"),
    ]
    requirements = (tmp_path / "m" / "requirements.txt").read_text(encoding="utf-8")
    assert all(f"{n}==" in requirements for n in ("mlflow", "numpy", "pandas"))
    assert get_adapter("logit").predict(get_adapter("logit").load(tmp_path / "m"), FEATURES, rows[:20]) == (
        get_adapter("logit").predict(model, FEATURES, rows[:20])
    )


def test_mlflow_pyfunc_scores_like_the_adapter(logit_pyfunc_fitted: tuple[LogitModel, list], tmp_path: Path) -> None:
    model, rows = logit_pyfunc_fitted
    get_adapter("logit").save(model, tmp_path / "m", FEATURES, rows)
    loaded = pyfunc.load_model(str(tmp_path / "m"))
    same_scores(loaded.predict(frame(rows)), rows, model)


def test_the_pyfunc_refuses_a_missing_or_null_feature(
    logit_pyfunc_fitted: tuple[LogitModel, list], tmp_path: Path
) -> None:
    model, rows = logit_pyfunc_fitted
    get_adapter("logit").save(model, tmp_path / "m", FEATURES, rows)
    scorer = logit_pyfunc.load_pyfunc(str(tmp_path / "m" / PARAMS_FILE))
    with pytest.raises(ValueError, match="lacks features: x2"):
        scorer.predict(frame(rows[:3]).drop(columns=["x2"]))
    nulls = frame(rows[:3]).astype(object)
    nulls.loc[1, "x1"] = None
    with pytest.raises(ValueError, match="null features: x1"):
        scorer.predict(nulls)
    with pytest.raises(ValueError, match="4 estimates for 4 features"):
        logit_pyfunc.LogitPyfuncModel(NAMES, [0.0] * 4)


def test_the_loader_module_imports_nothing_from_bricksmith() -> None:
    tree = ast.parse(Path(logit_pyfunc.__file__).read_text(encoding="utf-8"))
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert imported <= {"__future__", "json", "pathlib", "typing", "numpy", "pandas"}


def test_a_training_run_logs_the_pyfunc_flavor(tmp_path: Path) -> None:
    store, client = make_store(tmp_path)
    result = train_model(store, get_adapter("logit"), SPEC, synthetic_rows(400), experiment="/exp/logit")
    logged = client.root / result.run_id / "model"
    assert "python_function" in (logged / "MLmodel").read_text(encoding="utf-8")
    assert json.loads((logged / PARAMS_FILE).read_text(encoding="utf-8"))["features"][0] == {
        "name": "x1",
        "type": "double",
    }


@pytest.fixture
def local_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: ANN401 - a ModelStore
    """A real MLflow tracking store and registry in a temporary sqlite database."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    uri = f"sqlite:///{tmp_path / 'mlflow.db'}"
    client = mlflow.MlflowClient(tracking_uri=uri, registry_uri=uri)
    return ModelStore(client, uris=(uri, uri), sleep=lambda _: None)


def test_a_registered_version_scores_through_mlflow_and_a_fresh_process(
    local_store: Any,  # noqa: ANN401 - a ModelStore
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = synthetic_rows(400)
    result = train_model(local_store, get_adapter("logit"), SPEC, rows, experiment="/exp/logit")
    version = register_run(local_store, "synthetic_logit", SPEC.model, result.run_id)
    assert version == 1
    resolved = local_store.resolve("synthetic_logit", SPEC.model, version=1)
    model, meta = load_model(local_store, get_adapter("logit"), resolved, Path("load"), contract=FEATURES)
    assert isinstance(model, LogitModel) and meta.adapter == "logit"  # noqa: PT018
    monkeypatch.setenv("MLFLOW_TRACKING_URI", local_store.uris[0])
    monkeypatch.setenv("MLFLOW_REGISTRY_URI", local_store.uris[1])
    loaded = pyfunc.load_model("models:/synthetic_logit/1")
    probe = rows[:25]
    same_scores(loaded.predict(frame(probe)), probe, model)
    scored = predict_in_subprocess(local_store, resolved, [{n: r[n] for n in NAMES} for r in probe], adapter="logit")
    expected = get_adapter("logit").predict(model, FEATURES, probe)
    assert [s["score"] for s in scored] == pytest.approx([e["score"] for e in expected], abs=1e-12)
    with pytest.raises(ModelIncompatibleError, match="needs adapter 'logit', not 'sklearn'"):
        predict_in_subprocess(local_store, resolved, probe[:1])

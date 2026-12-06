"""A registered ``logit`` version scores a Spark DataFrame through ``mlflow.pyfunc.spark_udf`` (local Spark).

Runs under ``scripts/local_spark_check.py`` style environments (classic pyspark plus mlflow); the project environment
skips it like every ``local_spark`` test.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from bricksmith.mlops.adapter import contract_of, get_adapter
from bricksmith.mlops.store import ModelStore
from bricksmith.mlops.training import register_run, train_model
from tests.unit.mlops.test_logit_adapter import SPEC, synthetic_rows

pytest.importorskip("numpy")
mlflow = pytest.importorskip("mlflow")
pyfunc = pytest.importorskip("mlflow.pyfunc")
artifacts = pytest.importorskip("mlflow.artifacts")

FEATURES = contract_of(SPEC)
DDL = "id BIGINT, x1 DOUBLE, x2 DOUBLE, noise DOUBLE, flag BOOLEAN"


def test_spark_udf_scores_a_registered_version_like_the_adapter(
    local_spark: Any,  # noqa: ANN401 - a SparkSession
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    uri = f"sqlite:///{tmp_path / 'mlflow.db'}"
    monkeypatch.setenv("MLFLOW_TRACKING_URI", uri)
    monkeypatch.setenv("MLFLOW_REGISTRY_URI", uri)
    store = ModelStore(mlflow.MlflowClient(tracking_uri=uri, registry_uri=uri), uris=(uri, uri), sleep=lambda _: None)
    rows = synthetic_rows(400)
    adapter = get_adapter("logit")
    result = train_model(store, adapter, SPEC, rows, experiment="/exp/logit")
    assert register_run(store, "synthetic_logit", SPEC.model, result.run_id) == 1

    probe = rows[:40]
    frame = local_spark.createDataFrame([(r["id"], r["x1"], r["x2"], r["noise"], r["flag"]) for r in probe], DDL)
    udf = pyfunc.spark_udf(local_spark, "models:/synthetic_logit/1", result_type="score double, prediction bigint")
    scored = frame.withColumn("out", udf(*[n for n, _ in FEATURES])).select("id", "out.score", "out.prediction")
    got = {row["id"]: (row["score"], row["prediction"]) for row in scored.collect()}

    model = adapter.load(Path(artifacts.download_artifacts("models:/synthetic_logit/1", dst_path="dl")))
    expected = adapter.predict(model, FEATURES, probe)
    assert [got[r["id"]][0] for r in probe] == pytest.approx([e["score"] for e in expected], abs=1e-12)
    assert [got[r["id"]][1] for r in probe] == [e["prediction"] for e in expected]

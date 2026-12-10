"""Model datasets on the selected workspace: two model identities in one schema built through the runner."""
# ruff: noqa: PT018 - dense assertions on hand-derived values

from __future__ import annotations

import dataclasses
import json
import shutil
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.graph import load_graph
from bricksmith.mlops import DatasetValidationError, load_spec_file
from bricksmith.mlops.reference import key_text, sample_fraction
from bricksmith.mlops.spark import sample_column, validate_frame
from bricksmith.plan import build_plan
from bricksmith.runner import apply_plan
from bricksmith.storage import SparkTableIO

if TYPE_CHECKING:
    from bricksmith.clients import Clients
    from bricksmith.context import ExecutionContext

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "shared_schema"


def rows(spark: Any, name: str, order: str) -> list[dict[str, Any]]:  # noqa: ANN401
    return [r.asDict() for r in spark.table(name).orderBy(*order.split(",")).collect()]


def test_two_models_in_one_schema_build_through_the_runner(
    remote_context: ExecutionContext, remote_clients: Clients, test_schema: str, tmp_path: Path
) -> None:
    spark = remote_clients.spark()
    catalog = remote_context.catalog or ""
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("__pycache__", "churn_model.py"))
    context = dataclasses.replace(remote_context, catalogs={"demo": catalog}, schemas={"ml": test_schema})
    graph = load_graph(project, context=context)
    assert graph.ok
    # The example's snapshots end at 2026-03-31: pin the clock so the latest closing is that month.
    plan = build_plan(graph, today=date(2026, 4, 15))
    assert not plan.errors
    report = apply_plan(plan, graph, project_root=project, execution=context, table_io=SparkTableIO(spark))
    assert report.ok, report.to_json()
    assert len(report.ids("succeeded")) >= 13  # monitoring and model tasks add more

    def t(name: str) -> str:
        return f"{catalog}.{test_schema}.{name}"

    # Churn: customers 2 and 6 are minors, 3 is inactive; each in both snapshots. The population is the spine: the
    # excluded rows stay, flagged by the cascade (customer 6 meets both rules, the first one declared is minor).
    population = rows(spark, t("churn_population"), "customer_id,snapshot_date")
    assert len(population) == 16
    flagged = [
        (r["customer_id"], str(r["snapshot_date"]), r["exclusion_first"], r["exclusion_rules"])
        for r in population
        if r["excluded"]
    ]
    assert flagged == [
        (2, "2026-01-31", "minor", ["minor"]), (2, "2026-03-31", "minor", ["minor"]),
        (3, "2026-01-31", "inactive", ["inactive"]), (3, "2026-03-31", "inactive", ["inactive"]),
        (6, "2026-01-31", "minor", ["minor", "inactive"]), (6, "2026-03-31", "minor", ["minor", "inactive"]),
    ]  # fmt: skip
    # The exclusions table is the composition per snapshot and rule: total, excluded, rows meeting the rule, rows
    # whose first rule it is.
    composition = [
        (str(r["snapshot_date"]), r["rule"], r["total"], r["excluded"], r["met"], r["first"])
        for r in rows(spark, t("churn_exclusions"), "snapshot_date,rule")
    ]
    assert composition == [
        ("2026-01-31", "inactive", 8, 3, 2, 1), ("2026-01-31", "minor", 8, 3, 2, 2),
        ("2026-03-31", "inactive", 8, 3, 2, 1), ("2026-03-31", "minor", 8, 3, 2, 2),
    ]  # fmt: skip
    training = rows(spark, t("churn_training"), "customer_id,snapshot_date")
    assert (
        len(training) == 10
        and sum(r["split"] == "train" for r in training) == 5
        and sum(r["churned"] for r in training) == 4
    )
    assert spark.table(t("churn_prediction")).count() == 5  # snapshot 2026-03-31, five admitted customers
    # Upsell: seeded sample keeps customers 3, 4, 7, 8; customer 4 has low tenure.
    up_population = rows(spark, t("upsell_population"), "customer_id,snapshot_date")
    assert sorted({r["customer_id"] for r in up_population}) == [3, 4, 7, 8] and len(up_population) == 8
    assert [(r["customer_id"], r["exclusion_first"]) for r in up_population if r["excluded"]] == [(4, "low_tenure")] * 2
    up_composition = [
        (str(r["snapshot_date"]), r["rule"], r["total"], r["excluded"], r["met"], r["first"])
        for r in rows(spark, t("upsell_exclusions"), "snapshot_date,rule")
    ]
    assert up_composition == [
        ("2026-01-31", "low_tenure", 4, 1, 1, 1), ("2026-01-31", "minor", 4, 1, 0, 0),
        ("2026-03-31", "low_tenure", 4, 1, 1, 1), ("2026-03-31", "minor", 4, 1, 0, 0),
    ]  # fmt: skip
    up_training = rows(spark, t("upsell_training"), "customer_id,snapshot_date")
    assert sorted({r["customer_id"] for r in up_training}) == [3, 7, 8] and len(up_training) == 6
    assert {r["customer_id"]: r["segment"] for r in up_training} == {3: "pro", 7: "basic", 8: "pro"}
    # Provenance: one row per model, with fingerprint and pinned input versions.
    for model, short in (("churn_v1", "churn"), ("upsell_v1", "upsell")):
        (prov,) = rows(spark, t(f"{short}_provenance"), "model")
        assert prov["model"] == model and prov["dataset"] == "training" and len(prov["fingerprint"]) == 64
        inputs = json.loads(prov["inputs"])
        assert (
            len(inputs) == 3 and all(isinstance(v, int) for v in inputs.values()) and json.loads(prov["unpinned"]) == []
        )
        assert json.loads(prov["counts"]) == {"rows": 10 if short == "churn" else 6}
    # Spark and the pure reference sample identically (hash parity).
    spec = load_spec_file(project / "models/upsell_v1.toml")
    assert spec.sample is not None
    sampled = sorted(
        {r["customer_id"] for r in spark.table(t("customer_features")).filter(sample_column(spec)).collect()}
    )
    reference = [
        c
        for c in range(1, 9)
        if sample_fraction(spec.sample.seed, key_text({"customer_id": c}, spec.key)) < spec.sample.fraction
    ]
    assert sampled == reference == [3, 4, 7, 8]  # the seeded key sample, before the exclusions
    # Immature labels are diagnosed on the Spark training dataset before fitting.
    immature = dataclasses.replace(load_spec_file(project / "models/churn_v1.toml"), reference_date=date(2026, 4, 15))
    verdict = validate_frame(spark.table(t("churn_training")), immature)
    assert verdict.codes() == ["immature_label", "label_after_reference"]
    assert next(f for f in verdict.findings if f.code == "immature_label").count == 5
    with pytest.raises(DatasetValidationError):
        verdict.require()
    assert validate_frame(spark.table(t("churn_training")), load_spec_file(project / "models/churn_v1.toml")).ok

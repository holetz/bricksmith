"""Per-segment models: spec segments, graph expansion, per-segment runs, versions and pass-through (synthetic)."""
# ruff: noqa: PT018 - dense assertions on hand-derived values

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.graph import load_graph
from bricksmith.mlops.errors import DatasetError
from bricksmith.mlops.spec import parse_spec, segment_model_name

if TYPE_CHECKING:
    from pathlib import Path

TASKS = """
from bricksmith.mlops.tasks import evaluate_task, predict_task, train_task
from bricksmith.tasks import Evaluate, Predict, Train


class OrdersTrain(Train):
    outputs = "orders_runs_{segment}"
    external = ("src.raw.orders_training", "src.raw.orders_provenance")
    model = "orders_v1"
    spec = "models/orders_v1.json"
    adapter = "threshold"
    segmented = True

    def run(self, ctx):
        training = ctx.read_external("src.raw.orders_training")
        provenance = ctx.read_external("src.raw.orders_provenance")
        train_task(ctx, self, training, provenance, output="orders_runs_{segment}")


class OrdersEvaluate(Evaluate):
    outputs = "orders_metrics_{segment}"
    external = "src.raw.orders_training"
    model = "orders_v1"
    spec = "models/orders_v1.json"
    adapter = "threshold"
    version = 1
    segmented = True

    def run(self, ctx):
        evaluate_task(ctx, self, ctx.read_external("src.raw.orders_training"), output="orders_metrics_{segment}")


class OrdersPredict(Predict):
    outputs = "orders_scores_{segment}"
    external = "src.raw.orders_scoring"
    model = "orders_v1"
    spec = "models/orders_v1.json"
    adapter = "threshold"
    version = 1
    segmented = True

    def run(self, ctx):
        predict_task(ctx, self, ctx.read_external("src.raw.orders_scoring"), output="orders_scores_{segment}")
"""


def spec_data(**overrides: Any) -> dict[str, Any]:  # noqa: ANN401 - plain spec values
    """A synthetic spec: two modeled segments (``north``, ``south``) and one pass-through (``trial``)."""
    data: dict[str, Any] = {
        "model": "orders_v1",
        "columns": {"key": ["item_id"]},
        "segments": [
            {"name": "north", "where": {"column": "region", "op": "eq", "value": "n"}},
            {"name": "south", "where": {"column": "region", "op": "eq", "value": "s"}},
            {"name": "trial", "where": {"column": "region", "op": "eq", "value": "t"}, "passthrough": True},
        ],
        "features": [{"name": "size", "type": "double"}],
        "label": {"name": "returned", "type": "int", "maturity_days": 0},
    }
    data.update(overrides)
    return data


def test_segments_declare_passthrough_and_list_their_names() -> None:
    spec = parse_spec(spec_data())
    assert spec.segment_names() == ("north", "south", "trial")
    assert spec.segment_names(passthrough=False) == ("north", "south")
    assert spec.segment_names(passthrough=True) == ("trial",)
    assert spec.segment("trial").passthrough and not spec.segment("north").passthrough
    with pytest.raises(DatasetError, match="declares no segment 'east'"):
        spec.segment("east")
    assert segment_model_name("orders_v1", "north") == "orders_v1__north"


def test_passthrough_is_refused_outside_segments_and_must_be_a_boolean() -> None:
    exclusion = {"name": "x", "where": {"column": "size", "op": "lt", "value": 0}, "passthrough": True}
    with pytest.raises(DatasetError, match="unknown keys: passthrough"):
        parse_spec(spec_data(exclusions=[exclusion]))
    bad = spec_data()
    bad["segments"][0]["passthrough"] = "yes"
    with pytest.raises(DatasetError, match="passthrough must be true or false"):
        parse_spec(bad)


def test_the_canonical_hash_only_moves_when_passthrough_is_set() -> None:
    plain = spec_data()
    plain["segments"] = plain["segments"][:2]
    explicit = spec_data()
    explicit["segments"] = [{**s, "passthrough": False} for s in explicit["segments"][:2]]
    assert parse_spec(plain).config_hash() == parse_spec(explicit).config_hash()
    assert "passthrough" not in parse_spec(plain).to_dict()["segments"][0]
    assert parse_spec(spec_data()).to_dict()["segments"][2]["passthrough"] is True


def make_project(root: Path, *, tasks: str = TASKS, spec: dict[str, Any] | None = None) -> Path:
    """Write a synthetic project: ``bricksmith.toml``, the spec file and the model tasks under ``demo/ml``."""
    (root / "models").mkdir(parents=True)
    (root / "bricksmith.toml").write_text("", encoding="utf-8")
    (root / "models/orders_v1.json").write_text(json.dumps(spec or spec_data()), encoding="utf-8")
    (root / "catalogs/demo/ml").mkdir(parents=True)
    (root / "catalogs/demo/ml/orders_model.py").write_text(tasks, encoding="utf-8")
    return root


def test_a_segmented_task_expands_into_one_node_per_segment(tmp_path: Path) -> None:
    graph = load_graph(make_project(tmp_path))
    assert graph.ok, graph.diagnostics
    ids = sorted(t.id for t in graph.tasks)
    assert ids == [
        "demo.ml.orders_evaluate[segment=north]",
        "demo.ml.orders_evaluate[segment=south]",
        "demo.ml.orders_predict[segment=north]",
        "demo.ml.orders_predict[segment=south]",
        "demo.ml.orders_predict[segment=trial]",
        "demo.ml.orders_train[segment=north]",
        "demo.ml.orders_train[segment=south]",
    ]
    outputs = {t.id: t.outputs for t in graph.tasks}
    assert outputs["demo.ml.orders_predict[segment=trial]"] == ("demo.ml.orders_scores_trial",)
    assert outputs["demo.ml.orders_train[segment=north]"] == ("demo.ml.orders_runs_north",)


def test_a_task_without_segmented_keeps_one_node(tmp_path: Path) -> None:
    graph = load_graph(make_project(tmp_path, tasks=TASKS.replace("_{segment}", "").replace("segmented = True", "")))
    assert graph.ok, graph.diagnostics
    names = sorted(t.id for t in graph.tasks)
    assert names == ["demo.ml.orders_evaluate", "demo.ml.orders_predict", "demo.ml.orders_train"]


ONLY_PASSTHROUGH = [{"name": "t", "where": {"column": "r", "op": "eq", "value": 1}, "passthrough": True}]
WITH_VARIANTS = TASKS.replace("segmented = True", "segmented = True\n    variants = [{'segment': 'north'}]", 1)


@pytest.mark.parametrize(
    ("tasks", "spec", "message"),
    [
        (WITH_VARIANTS, None, "remove variants"),
        (TASKS, spec_data(segments=[]), "declares no segments"),
        (TASKS, spec_data(segments=ONLY_PASSTHROUGH), "all are passthrough"),
        (TASKS.replace("segmented = True", "segmented = 'yes'", 1), None, "segmented must be True or False"),
        (TASKS.replace("models/orders_v1.json", "models/missing.json", 1), None, "cannot read spec file missing.json"),
    ],
)
def test_segmented_declarations_that_cannot_expand_are_diagnosed(
    tmp_path: Path, tasks: str, spec: dict[str, Any] | None, message: str
) -> None:
    graph = load_graph(make_project(tmp_path, tasks=tasks, spec=spec))
    train = [
        d.message for d in graph.diagnostics if d.code == "invalid_declaration" and d.subject.endswith(":OrdersTrain")
    ]
    assert len(train) == 1 and train[0].startswith("orders_train: ") and message in train[0]

"""Per-segment models: spec segments, graph expansion, per-segment runs, versions and pass-through (synthetic)."""
# ruff: noqa: PT018 - dense assertions on hand-derived values

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.graph import load_graph
from bricksmith.mlops import tasks as model_tasks
from bricksmith.mlops.errors import DatasetError, ModelError, ModelIncompatibleError
from bricksmith.mlops.spec import parse_spec, segment_model_name
from bricksmith.mlops.training import TAG_SEGMENT, register_run
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, apply_plan
from tests.unit.mlops.test_models import ThresholdAdapter, make_store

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
        "reference_date": "2026-06-01",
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


def history() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Labelled rows (train in January, evaluation in March) and unlabelled rows for every region.

    North returns large items (size >= 20), south small ones (size < 5): one model across both would mix the
    two rules, a model per segment learns each. ``segment`` is what the dataset builders write.
    """
    sizes = {"north": [(1, 2.0, 0), (2, 20.0, 1), (3, 30.0, 1)], "south": [(4, 1.0, 1), (5, 8.0, 0), (6, 9.0, 0)]}
    labelled = []
    for day, label_day, split in (("2026-01-31", "2026-01-31", "train"), ("2026-03-31", "2026-03-31", "evaluation")):
        for segment, items in sizes.items():
            labelled += [
                {"item_id": i, "snapshot_date": day, "feature_time": day, "segment": segment, "region": segment[0],
                 "size": size, "returned": y, "label_time": label_day, "split": split}
                for i, size, y in items
            ]  # fmt: skip
    scoring = [
        {"item_id": i, "snapshot_date": "2026-05-31", "feature_time": "2026-05-31", "segment": segment, "size": size}
        for segment, items in (*sizes.items(), ("trial", [(7, 50.0, None)]))
        for i, size, _ in items
    ]
    return labelled, scoring


def run(root: Path, io: InMemoryTableIO, graph: Any, roots: list[str]) -> Any:  # noqa: ANN401 - graph and report
    context = ExecutionContext(environment="test", parameters={model_tasks.EXPERIMENT_PARAMETER: "/exp/orders"})
    plan = build_plan(graph, roots=roots)
    return apply_plan(plan, graph, project_root=root, execution=context, table_io=io, concurrency=1)


def test_the_whole_segmented_flow_runs_locally(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_project(tmp_path / "project")
    store, client = make_store(tmp_path)
    adapter = ThresholdAdapter()
    monkeypatch.setattr(model_tasks, "_store", lambda *_: store)
    monkeypatch.setattr(model_tasks, "get_adapter", lambda _: adapter)
    labelled, scoring = history()
    io = InMemoryTableIO(
        {"src.raw.orders_training": labelled, "src.raw.orders_provenance": [], "src.raw.orders_scoring": scoring}
    )
    tables: dict[str, Any] = io.tables
    graph = load_graph(root)
    report = run(root, io, graph, ["demo.ml.orders_train"])  # a bare id selects every segment's node
    assert report.ok, report.to_dict()
    assert adapter.fits == 2
    records = {segment: tables[f"demo.ml.orders_runs_{segment}"][0] for segment in ("north", "south")}
    for segment, record in records.items():
        assert record["segment"] == segment and record["registered_name"] == f"demo.ml.orders_v1__{segment}"
        assert client.get_run(record["run_id"]).data.tags[TAG_SEGMENT] == segment
    assert {client.runs[r["run_id"]].data.tags["bricksmith_model"] for r in records.values()} == {"orders_v1"}

    for segment, record in records.items():
        name = record["registered_name"]
        with pytest.raises(ModelIncompatibleError, match="trained for segment"):
            register_run(store, name, "orders_v1", record["run_id"], segment="trial")
        assert register_run(store, name, "orders_v1", record["run_id"], segment=segment) == 1
        assert client.versions[name, 1].tags[TAG_SEGMENT] == segment

    report = run(root, io, graph, ["demo.ml.orders_evaluate", "demo.ml.orders_predict"])
    assert report.ok, report.to_dict()
    north = {m["metric"]: m["value"] for m in tables["demo.ml.orders_metrics_north"]}
    assert north["accuracy"] == 1.0  # the north cut-off (mean size 17.3) separates north returns exactly
    assert {r["model_version"] for r in tables["demo.ml.orders_metrics_south"]} == {1}
    scores = {s: tables[f"demo.ml.orders_scores_{s}"] for s in ("north", "south", "trial")}
    assert sorted(r["item_id"] for r in scores["north"]) == [1, 2, 3]
    assert sorted(r["item_id"] for r in scores["south"]) == [4, 5, 6]
    assert {(r["model"], r["model_version"]) for r in scores["south"]} == {("orders_v1", 1)}
    assert scores["trial"] == [
        {"item_id": 7, "snapshot_date": "2026-05-31", "score": None, "prediction": None, "model": "orders_v1",
         "model_version": None}
    ]  # fmt: skip


def test_registering_a_segment_run_without_its_segment_is_refused(tmp_path: Path) -> None:
    store, _ = make_store(tmp_path)
    labelled, _ = history()
    spec = parse_spec(spec_data())
    rows = [r for r in labelled if r["segment"] == "north"]
    run_id = model_tasks.train_model(store, ThresholdAdapter(), spec, rows, experiment="/e", segment="north").run_id
    with pytest.raises(ModelIncompatibleError, match="trained for segment 'north', not no segment"):
        register_run(store, "c.s.orders_v1", "orders_v1", run_id)
    plain = model_tasks.train_model(store, ThresholdAdapter(), spec, rows, experiment="/e").run_id
    with pytest.raises(ModelIncompatibleError, match="trained for no segment, not segment 'north'"):
        register_run(store, "c.s.orders_v1__north", "orders_v1", plain, segment="north")


def test_a_segmented_helper_without_a_segment_variant_fails(tmp_path: Path) -> None:
    from bricksmith.runner.loader import load_task_class  # noqa: PLC0415

    root = make_project(tmp_path)
    task = load_task_class(root, "catalogs/demo/ml/orders_model.py", "OrdersTrain")
    ctx = type("Ctx", (), {"variant": {}})()
    with pytest.raises(ModelError, match="carries no 'segment' variant"):
        model_tasks.train_task(ctx, task(), [], [], output="orders_runs_{segment}")


def cli(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, Any]:
    from bricksmith.cli.main import main  # noqa: PLC0415

    code = main(["--json", "model", *argv])
    out = capsys.readouterr()
    return code, json.loads(out.out) if code == 0 else out.err


def test_model_commands_target_one_segment(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from bricksmith.mlops import model_cli  # noqa: PLC0415

    root = str(make_project(tmp_path / "project"))
    code, payload = cli(capsys, "train", "--project", root, "--model", "orders_v1", "--segment", "south")
    assert code == 0, payload
    assert payload["tasks"] == ["demo.ml.orders_train[segment=south]"]
    assert payload["name"] == "demo.ml.orders_v1__south"
    code, err = cli(capsys, "train", "--project", root, "--model", "orders_v1")
    assert code != 0 and "pass --segment (one of north, south, trial)" in err
    code, err = cli(capsys, "train", "--project", root, "--model", "orders_v1", "--segment", "east")
    assert code != 0 and "no segmented task for segment 'east'" in err
    code, err = cli(capsys, "train", "--project", root, "--model", "orders_v1", "--segment", "trial")
    assert code != 0 and "has no train task" in err  # a pass-through segment has no model to train

    store, _ = make_store(tmp_path)
    monkeypatch.setattr(model_cli, "_store", lambda _found: store)
    labelled, _ = history()
    spec = parse_spec(spec_data())
    rows = [r for r in labelled if r["segment"] == "north"]
    run_id = model_tasks.train_model(store, ThresholdAdapter(), spec, rows, experiment="/e", segment="north").run_id
    register = ("register", "--project", root, "--model", "orders_v1", "--run-id", run_id)
    code, err = cli(capsys, *register, "--segment", "south")
    assert code != 0 and "trained for segment 'north', not 'south'" in err
    code, payload = cli(capsys, *register, "--segment", "north", "--apply")
    assert code == 0, payload
    assert (payload["name"], payload["segment"], payload["version"]) == ("demo.ml.orders_v1__north", "north", 1)

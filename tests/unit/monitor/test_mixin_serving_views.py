"""Class-based monitors declare ``serving``, ``serving_sync`` and ``views`` through their mixin attributes."""

from __future__ import annotations

import textwrap
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.graph import load_graph
from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.model import hook, parse_config
from bricksmith.monitor.model.engine import Outcome
from bricksmith.monitor.model.hook import Declaration, create_views, resolve
from bricksmith.monitor.model.tables import KINDS, SCHEMAS, view_statements
from bricksmith.monitor.stability import hook as stability_hook
from bricksmith.monitor.views import fingerprint, stamped
from bricksmith.plan import build_plan

if TYPE_CHECKING:
    from pathlib import Path

SERVING_NAMES = ("main.risk.model_monitoring_serving_status",)
TASKS = """
from bricksmith.tasks import ModelMonitor, StabilityMonitor, Task


class Scores(ModelMonitor, StabilityMonitor, Task):
    outputs = "scores"
    monitoring_model = "churn"
    monitoring_period = "month"
    monitoring_score = "score"
    monitoring_sample = "sample"
    monitoring_references = {references!r}
    monitoring_serving = True
    monitoring_serving_sync = {sync!r}
    monitoring_views = True
    stability_period = "month"
    stability_serving = True
    stability_serving_sync = ["main.risk.stability_serving_status"]

    def run(self, ctx):
        ctx.write("scores", [])
"""
REFERENCES = {"development": {"sample": "dev"}, "out_of_time": {"start": "2025-07", "end": "2025-09"}}
MODEL = {"model": "churn", "period": "month", "score": "score", "sample": "sample", "references": REFERENCES}
OUTPUTS = {"scores": "main.risk.scores"}


def _entry(root: Path) -> Any:  # noqa: ANN401 - a plan entry
    path = root / "catalogs/main/risk/scores.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(TASKS).format(sync=list(SERVING_NAMES), references=REFERENCES), encoding="utf-8")
    graph = load_graph(root, context=ExecutionContext(environment="test", parameters={}))
    return build_plan(graph).entry("main.risk.scores")


def test_class_based_tasks_declare_serving_sync_and_views(tmp_path: Path) -> None:
    entry = _entry(tmp_path)
    config = hook.declarations(entry)[0].config
    assert (config.serving, config.serving_sync, config.views) == (True, SERVING_NAMES, True)
    from bricksmith.monitor.stability import hook as stability  # noqa: PLC0415 - local to the check

    stable = stability.declarations(entry)[0].config
    assert (stable.serving, stable.serving_sync) == (True, ("main.risk.stability_serving_status",))


def test_the_mixin_attributes_are_off_when_unset() -> None:
    from bricksmith.tasks import ModelMonitor, StabilityMonitor  # noqa: PLC0415 - local to the check

    assert ModelMonitor.mixin_options({}) == {}
    assert StabilityMonitor.mixin_options({}) == {}
    assert ModelMonitor.mixin_options({"monitoring_views": True}) == {"views": True}
    assert StabilityMonitor.mixin_options({"stability_serving": True}) == {"serving": True}


def test_views_is_off_by_default_and_serialized_only_when_on() -> None:
    assert not parse_config(MODEL).views
    assert "views" not in parse_config(MODEL).to_dict()
    assert parse_config({**MODEL, "views": True}).to_dict()["views"] is True


def test_views_must_be_true_or_false() -> None:
    with pytest.raises(MonitorError):
        parse_config({**MODEL, "views": "yes"})


class _Spark:
    def __init__(self, fail_on: str = "") -> None:
        self.statements: list[str] = []
        self.fail_on = fail_on

    def sql(self, statement: str) -> None:
        if statement.startswith("SHOW "):
            return
        if self.fail_on and self.fail_on in statement:
            msg = "no privilege"
            raise RuntimeError(msg)
        self.statements.append(statement)


def _declaration(**extra: Any) -> Declaration:  # noqa: ANN401 - declaration options
    return resolve({**MODEL, **extra}, OUTPUTS)[0]


def test_a_declaration_with_views_creates_every_dashboard_view() -> None:
    spark = _Spark()
    assert create_views(spark, _declaration(views=True)) == []
    expected = view_statements("main.risk", "model_monitoring_")
    assert spark.statements == [stamped(s, fingerprint(s, SCHEMAS)) for s in expected]


def test_without_views_or_spark_no_view_is_created() -> None:
    spark = _Spark()
    assert create_views(spark, _declaration()) == []
    assert create_views(None, _declaration(views=True)) == []
    assert spark.statements == []


def test_a_failed_view_is_reported_and_the_rest_still_run() -> None:
    spark = _Spark(fail_on="model_monitoring_model_status\n")
    errors = create_views(spark, _declaration(views=True))
    assert len(errors) == 1
    assert errors[0].startswith("main.risk.model_monitoring_model_status: no privilege")
    assert len(spark.statements) == len(view_statements("main.risk")) - 1


def _run_with(monkeypatch: pytest.MonkeyPatch, *, views: bool, view_errors: list[str]) -> Outcome:
    order: list[str] = []
    monkeypatch.setattr(hook, "_IOStore", lambda *_a: object())
    monkeypatch.setattr(hook, "_write", lambda _s, kind, _r: order.append(f"write:{kind}"))
    monkeypatch.setattr(hook, "input_version", lambda *_a: "")
    monkeypatch.setattr(hook, "create_views", lambda *_a: order.append("views") or view_errors)
    monkeypatch.setattr(hook, "create_serving", lambda *_a: [])
    result = SimpleNamespace(
        tables={key: [] for key in KINDS}, outcome=Outcome(model="churn", status="ok", message="ok")
    )
    monkeypatch.setattr(hook, "check", lambda *_a, **_k: result)
    ctx = SimpleNamespace(io=SimpleNamespace(read=lambda _p: object(), spark=object()), task_id="t")
    outcome = hook._check_one(ctx, _declaration(views=views), "run-1")  # noqa: SLF001  # pyright: ignore[reportArgumentType]
    assert order[-1] == "views", order  # after the run record, the last table written
    return outcome


def test_the_hook_creates_the_views_after_the_run_record(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run_with(monkeypatch, views=True, view_errors=[]).message == "ok"


def test_a_failed_view_is_reported_in_the_outcome_without_failing_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    outcome = _run_with(monkeypatch, views=True, view_errors=["v: boom"])
    assert outcome.status == "ok"
    assert outcome.message == "ok (views not created: v: boom)"


def test_the_stability_hook_still_exposes_its_views_step() -> None:
    assert callable(stability_hook.create_views)

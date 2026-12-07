"""Staged plans: running targets move to their staging names and the reads of them follow; nothing else does."""

from __future__ import annotations

import json
import textwrap
from datetime import date
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import resolve_context
from bricksmith.errors import PlanError
from bricksmith.graph import load_graph
from bricksmith.plan import Plan, build_batch_plan, build_plan, plan_again, validate_plan
from bricksmith.staging import StagingRule
from bricksmith.tasks.declaration import DATA, TEMPORAL

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.graph import TaskGraph

TASKS = {
    "catalogs/core/sales/orders.py": """
        from bricksmith.tasks import Task

        class Orders(Task):
            def run(self, ctx): ...
    """,
    "catalogs/core/sales/rates.py": """
        from bricksmith.tasks import Task

        class Rates(Task):
            def run(self, ctx): ...
    """,
    "catalogs/core/sales/totals.py": """
        from bricksmith.tasks import Task

        class Totals(Task):
            reads = ["orders", "rates"]
            def run(self, ctx): ...
    """,
    "catalogs/core/sales/trend.py": """
        from bricksmith.tasks import Task

        class Trend(Task):
            def run(self, ctx):
                ctx.write("trend", ctx.read_state("orders"))
    """,
}

RULE = StagingRule()
ORDERS, RATES, TOTALS = "core.sales.orders", "core.sales.rates", "core.sales.totals"


def project(root: Path) -> Path:
    for relative, text in TASKS.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    return root


def graph_of(root: Path) -> TaskGraph:
    return load_graph(root, context=resolve_context(environ={}))


def test_running_targets_take_their_staging_names_and_keep_the_consumed_one(tmp_path: Path) -> None:
    graph = graph_of(project(tmp_path))
    plan = build_plan(graph, roots=[TOTALS], staging=RULE)
    assert plan.errors == ()
    for task_id, consumed in ((ORDERS, ORDERS), (RATES, RATES), (TOTALS, TOTALS)):
        (target,) = plan.entry(task_id).targets
        assert (target.physical, target.staged_from) == (RULE.name(consumed), consumed)
    assert dict(plan.selection.staging) == RULE.to_dict()


def test_reads_of_targets_written_in_the_run_follow_them_to_staging(tmp_path: Path) -> None:
    graph = graph_of(project(tmp_path))
    plan = build_plan(graph, roots=[TOTALS], staging=RULE)
    reads = {r.reference: (r.physical, r.staged_from) for r in plan.entry(TOTALS).reads}
    assert reads == {"orders": (RULE.name(ORDERS), ORDERS), "rates": (RULE.name(RATES), RATES)}


def test_a_read_whose_producer_does_not_run_stays_on_the_consumed_table(tmp_path: Path) -> None:
    graph = graph_of(project(tmp_path))
    plan = build_plan(graph, roots=[TOTALS], exclude=[RATES], partial=True, staging=RULE)
    reads = {r.reference: (r.physical, r.staged_from) for r in plan.entry(TOTALS).reads}
    assert reads == {"orders": (RULE.name(ORDERS), ORDERS), "rates": (RATES, "")}


def test_temporal_reads_stay_on_the_consumed_table(tmp_path: Path) -> None:
    graph = graph_of(project(tmp_path))
    plan = build_plan(graph, roots=["core.sales.trend", ORDERS], staging=RULE)
    (read,) = plan.entry("core.sales.trend").reads
    assert (read.kind, read.physical, read.staged_from) == (TEMPORAL, ORDERS, "")
    assert plan.entry(ORDERS).targets[0].physical == RULE.name(ORDERS)


def test_skipped_entries_are_left_alone(tmp_path: Path) -> None:
    graph = graph_of(project(tmp_path))
    plan = build_plan(graph, roots=[TOTALS], done=[ORDERS], staging=RULE)
    assert plan.entry(ORDERS).targets[0].staged_from == ""
    reads = {r.reference: r.physical for r in plan.entry(TOTALS).reads if r.kind == DATA}
    assert reads["orders"] == ORDERS


def test_unstaged_plans_serialize_exactly_as_before(tmp_path: Path) -> None:
    graph = graph_of(project(tmp_path))
    plan = build_plan(graph, roots=[TOTALS])
    text = plan.to_json()
    assert "staged_from" not in text
    assert "staging" not in json.loads(text)["selection"]
    assert plan.fingerprint == build_plan(graph, roots=[TOTALS], staging=None).fingerprint


def test_a_staged_plan_round_trips_and_validates_offline(tmp_path: Path) -> None:
    graph = graph_of(project(tmp_path))
    plan = build_plan(graph, roots=[TOTALS], staging=StagingRule("_wip", "lab"))
    again = Plan.from_json(plan.to_json())
    assert again == plan
    assert plan_again(again, graph) == plan
    validate_plan(again, graph)
    assert again.entry(TOTALS).targets[0].physical == "lab.sales_wip.totals"


def test_the_rule_is_part_of_the_fingerprint(tmp_path: Path) -> None:
    graph = graph_of(project(tmp_path))
    plain = build_plan(graph, roots=[TOTALS])
    staged = build_plan(graph, roots=[TOTALS], staging=RULE)
    other = build_plan(graph, roots=[TOTALS], staging=StagingRule("_wip"))
    assert len({plain.fingerprint, staged.fingerprint, other.fingerprint}) == 3
    edited = json.loads(staged.to_json())
    edited["selection"]["staging"]["schema_suffix"] = "_wip"
    with pytest.raises(PlanError, match="fingerprint"):
        Plan.from_dict(edited)


def test_a_staging_name_that_is_a_consumed_output_is_an_error(tmp_path: Path) -> None:
    root = project(tmp_path)
    path = root / "catalogs/core/sales_staging/orders.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(TASKS["catalogs/core/sales/orders.py"]), encoding="utf-8")
    graph = graph_of(root)
    plan = build_plan(graph, roots=[TOTALS], staging=RULE)
    collision = [i for i in plan.errors if i.code == "staging_collision"]
    assert [i.subject for i in collision] == [ORDERS]
    assert "core.sales_staging.orders" in collision[0].message


def test_a_batch_plan_stages_every_period_and_replays(tmp_path: Path) -> None:
    graph = graph_of(project(tmp_path))
    plan = build_batch_plan(graph, [date(2026, 1, 31), date(2026, 2, 28)], roots=[TOTALS], staging=RULE)
    assert plan.errors == ()
    assert {t.staged_from for e in plan.to_run for t in e.targets} == {ORDERS, RATES, TOTALS}
    assert dict(plan.selection.staging) == RULE.to_dict()
    validate_plan(Plan.from_json(plan.to_json()), graph)

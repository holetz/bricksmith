"""The opt-in read fallback: levels chosen by an inspector, recorded in the plan, never used for writes."""

from __future__ import annotations

import textwrap
from dataclasses import replace
from datetime import date
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import resolve_context
from bricksmith.errors import StalePlanError
from bricksmith.graph import load_graph
from bricksmith.plan import (
    Plan,
    StaticInspector,
    WorkspaceInspector,
    build_batch_plan,
    build_plan,
    fallback_candidates,
    graph_fingerprint,
    resolve_read_fallback,
    validate_plan,
)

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
}

TOML = """
[targets.dev]
catalog_prefix = "dev_"
read_fallback = ["shared", "prod"]

[targets.shared.mappings.catalogs]
core = "core_shared"

[targets.prod]
"""

DEV_ORDERS, SHARED_ORDERS, PROD_ORDERS = "dev_core.sales.orders", "core_shared.sales.orders", "core.sales.orders"
PROD_RATES = "core.sales.rates"


def project(root: Path, toml: str = TOML) -> Path:
    for relative, text in TASKS.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    (root / "bricksmith.toml").write_text(toml, encoding="utf-8")
    return root


def dev_graph(root: Path, target: str = "dev") -> TaskGraph:
    return load_graph(root, context=resolve_context(target=target, environ={}))


def consumer_plan(graph: TaskGraph) -> Plan:
    return build_plan(graph, roots=["core.sales.totals"], upstream=False)


def reads(plan: Plan) -> dict[str, tuple[str, str]]:
    return {r.reference: (r.physical, r.level) for r in plan.entry("core.sales.totals").reads}


def test_without_fallback_the_unbuilt_upstream_is_a_closure_error(tmp_path: Path) -> None:
    plan = consumer_plan(dev_graph(project(tmp_path)))
    assert {i.code for i in plan.errors} == {"missing_upstream"}
    assert fallback_candidates(plan, dev_graph(tmp_path)) == ("core.sales.orders", "core.sales.rates")


def test_reads_bind_to_the_first_level_that_has_the_table(tmp_path: Path) -> None:
    graph = dev_graph(project(tmp_path))
    inspector = StaticInspector.of([SHARED_ORDERS, PROD_ORDERS, PROD_RATES])
    plan = resolve_read_fallback(consumer_plan(graph), graph, inspector)
    assert reads(plan) == {"orders": (SHARED_ORDERS, "shared"), "rates": (PROD_RATES, "prod")}
    assert plan.errors == ()
    assert dict(plan.selection.fallback) == {"core.sales.orders": "shared", "core.sales.rates": "prod"}
    assert [t.physical for t in plan.entry("core.sales.totals").targets] == ["dev_core.sales.totals"]


def test_the_active_target_wins_when_it_has_the_table(tmp_path: Path) -> None:
    graph = dev_graph(project(tmp_path))
    plan = resolve_read_fallback(consumer_plan(graph), graph, StaticInspector.of([DEV_ORDERS, PROD_ORDERS]))
    assert reads(plan)["orders"] == (DEV_ORDERS, "dev")


def test_no_level_leaves_the_read_on_the_target_with_a_warning(tmp_path: Path) -> None:
    graph = dev_graph(project(tmp_path))
    plan = resolve_read_fallback(consumer_plan(graph), graph, StaticInspector.of([PROD_ORDERS]))
    assert reads(plan)["rates"] == ("dev_core.sales.rates", "")
    assert dict(plan.selection.fallback)["core.sales.rates"] == ""
    warning = next(i for i in plan.issues if i.code == "fallback_unresolved")
    assert (warning.severity, warning.subject) == ("warning", "core.sales.rates")


def test_unresolved_read_keeps_its_closure_issue(tmp_path: Path) -> None:
    graph = dev_graph(project(tmp_path))
    plan = resolve_read_fallback(consumer_plan(graph), graph, StaticInspector.of([PROD_ORDERS]))
    codes = sorted((i.code, i.subject) for i in plan.issues)
    assert codes == [("fallback_unresolved", "core.sales.rates"), ("missing_upstream", "core.sales.rates")]


def test_writes_never_fall_back(tmp_path: Path) -> None:
    graph = dev_graph(project(tmp_path))
    full = build_plan(graph)
    assert fallback_candidates(full, graph) == ()
    resolved = resolve_read_fallback(full, graph, StaticInspector.of([PROD_ORDERS, PROD_RATES]))
    assert resolved.selection.fallback == ()
    forced = build_plan(graph, fallback={"core.sales.orders": "prod"})
    assert [i.code for i in forced.errors] == ["fallback_produced"]


def test_an_unknown_level_is_an_error(tmp_path: Path) -> None:
    graph = dev_graph(project(tmp_path))
    plan = build_plan(graph, roots=["core.sales.totals"], upstream=False, fallback={"core.sales.orders": "qa"})
    assert "unknown_fallback_level" in {i.code for i in plan.errors}


def test_a_reviewed_fallback_plan_validates_offline_and_round_trips(tmp_path: Path) -> None:
    graph = dev_graph(project(tmp_path))
    inspector = StaticInspector.of([PROD_ORDERS, PROD_RATES])
    plan = resolve_read_fallback(consumer_plan(graph), graph, inspector)
    again = Plan.from_json(plan.to_json())
    assert again == plan
    assert '"level": "prod"' in plan.to_json()
    validate_plan(again, graph)


def test_a_batch_plan_binds_its_reads_and_replays_offline(tmp_path: Path) -> None:
    graph = dev_graph(project(tmp_path))
    batch = build_batch_plan(graph, [date(2026, 1, 31), date(2026, 2, 28)], roots=["core.sales.totals"], upstream=False)
    assert {i.code for i in batch.errors} == {"missing_upstream"}
    plan = resolve_read_fallback(batch, graph, StaticInspector.of([PROD_ORDERS, PROD_RATES]))
    assert plan.errors == ()
    assert plan.selection.batch == ("2026-01-31", "2026-02-28")
    assert reads(plan) == {"orders": (PROD_ORDERS, "prod"), "rates": (PROD_RATES, "prod")}
    validate_plan(Plan.from_json(plan.to_json()), graph)


def test_a_changed_level_name_makes_the_plan_stale(tmp_path: Path) -> None:
    root = project(tmp_path)
    graph = dev_graph(root)
    plan = resolve_read_fallback(consumer_plan(graph), graph, StaticInspector.of([PROD_ORDERS, PROD_RATES]))
    (root / "bricksmith.toml").write_text(TOML + '\n[targets.prod.mappings.catalogs]\ncore = "core_p"\n')
    with pytest.raises(StalePlanError):
        validate_plan(plan, dev_graph(root))


def test_graphs_and_plans_without_levels_are_unchanged(tmp_path: Path) -> None:
    graph = dev_graph(project(tmp_path), target="prod")
    assert graph.read_levels == ()
    plan = consumer_plan(graph)
    assert resolve_read_fallback(plan, graph, StaticInspector.of([])) is plan
    assert "fallback" not in plan.selection.to_dict()
    assert "level" not in plan.to_json()
    assert graph_fingerprint(graph) == graph_fingerprint(replace(graph, read_levels=()))


def test_workspace_inspector_asks_tables_exists() -> None:
    asked: list[str] = []

    def exists(full_name: str) -> SimpleNamespace:
        asked.append(full_name)
        return SimpleNamespace(table_exists=full_name == PROD_ORDERS)

    inspector = WorkspaceInspector(SimpleNamespace(tables=SimpleNamespace(exists=exists)))
    assert inspector.exists(PROD_ORDERS)
    assert not inspector.exists(DEV_ORDERS)
    assert asked == [PROD_ORDERS, DEV_ORDERS]

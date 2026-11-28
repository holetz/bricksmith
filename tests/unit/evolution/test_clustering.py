"""Evolution changes the declared clustering and comment after creation, so later runs converge."""

from __future__ import annotations

import pytest

from bricksmith.evolution import SchemaSpecError, TableSchema, bridge, parse_maintenance, plan_maintenance
from bricksmith.evolution.planner import live_clustering, plan_migration

COLUMNS = [{"name": "id", "type": "bigint"}, {"name": "day", "type": "date"}]
DECLARED = TableSchema.from_dict({"columns": COLUMNS, "comment": "orders"})


def live(**properties: str) -> TableSchema:
    return TableSchema.from_dict({"columns": COLUMNS, "comment": "orders", "properties": properties})


@pytest.mark.parametrize(
    ("properties", "expected"),
    [
        ({}, ()),
        ({"clusteringColumns": '[["day"],["id"]]'}, ("day", "id")),
        ({"clusteringColumns": '[["info","region"]]'}, ("info.region",)),
        ({"clusterByAuto": "true", "clusteringColumns": '[["day"]]'}, "auto"),
    ],
)
def test_live_clustering_is_read_from_the_table_properties(properties: dict[str, str], expected: object) -> None:
    assert live_clustering(live(**properties)) == expected


def test_a_changed_clustering_is_one_compatible_operation_and_a_matching_one_is_a_no_op() -> None:
    plan = plan_migration("main.s.orders", DECLARED, live(clusteringColumns='[["id"]]'), cluster_by=["day"])
    assert [(op.kind, op.classification) for op in plan.operations] == [("set_clustering", "compatible")]
    assert [step.sql for step in plan.steps] == ["ALTER TABLE `main`.`s`.`orders` CLUSTER BY (`day`)"]
    assert plan_migration("t", DECLARED, live(clusteringColumns='[["day"]]'), cluster_by=["day"]).empty
    assert plan_migration("t", DECLARED, live(clusterByAuto="true"), cluster_by="auto").empty
    assert plan_migration("t", DECLARED, live(clusterByAuto="true")).empty
    auto = plan_migration("t", DECLARED, live(), cluster_by="auto")
    assert [step.sql for step in auto.steps] == ["ALTER TABLE `t` CLUSTER BY AUTO"]
    none = plan_migration("t", DECLARED, live(clusteringColumns='[["day"]]'), cluster_by=[])
    assert [step.sql for step in none.steps] == ["ALTER TABLE `t` CLUSTER BY NONE"]


def test_an_unreadable_clustering_property_is_an_error() -> None:
    with pytest.raises(SchemaSpecError, match="clusteringColumns"):
        live_clustering(live(clusteringColumns="not json"))


def test_a_write_converges_the_declared_comment_and_clustering(monkeypatch: pytest.MonkeyPatch) -> None:
    current = TableSchema.from_dict({"columns": COLUMNS, "comment": "old"})
    monkeypatch.setattr(bridge, "read_live", lambda *_: current)
    options = {
        "write": "overwrite",
        "schema": COLUMNS,
        "comment": "orders",
        "cluster_by": "auto",
        "evolution": {},
    }
    plan = bridge.plan_for_write(None, "t", None, options)
    assert plan is not None
    assert [op.kind for op in plan.operations] == ["set_table_comment", "set_clustering"]
    converged = TableSchema.from_dict(
        {"columns": COLUMNS, "comment": "orders", "properties": {"clusterByAuto": "true"}}
    )
    monkeypatch.setattr(bridge, "read_live", lambda *_: converged)
    again = bridge.plan_for_write(None, "t", None, options)
    assert again is not None
    assert again.empty


def test_maintenance_accepts_auto_clustering() -> None:
    plan = plan_maintenance("t", parse_maintenance({"cluster_by": "auto"}))
    assert [(step.description, step.sql) for step in plan.steps] == [
        ("set clustering to auto", "ALTER TABLE `t` CLUSTER BY AUTO")
    ]
    with pytest.raises(SchemaSpecError, match="column names or auto"):
        parse_maintenance({"cluster_by": "sometimes"})

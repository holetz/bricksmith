"""A Table's owner, tags, grants and column tags are governance controls; masks and row filters are applied."""

from __future__ import annotations

import datetime as dt
import json
import textwrap
from typing import TYPE_CHECKING, Any, ClassVar

import pytest

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK, ValidationError
from bricksmith.governance import (
    GovernanceConfigError,
    LiveResource,
    ResolvedResource,
    audit_governance,
    desired_state,
    parse_config,
    plan_governance,
    read_resource,
)
from bricksmith.governance.config import task_resource, task_resources, with_task_resources
from bricksmith.graph import load_graph
from bricksmith.tasks import MergeTable

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

TODAY = dt.date(2026, 11, 28)
T = "main.sales.orders"
CONFIG = parse_config({"version": 1, "principals": {"stewards": {"free": "group-b"}, "readers": {"free": "group-a"}}})
TASK = """
    from bricksmith.tasks import MergeTable

    class Orders(MergeTable):
        keys = "id"
        owner = "stewards"
        tags = {"domain": "sales"}
        grants = {"readers": "SELECT"}
        schema = {"id": "bigint", "email": {"type": "string", "tags": {"pii": "email"}}}
        masks = {"email": "main.sec.mask_email"}

    class Plain(MergeTable):
        keys = "id"
        schema = {"id": "bigint"}
"""


class Orders(MergeTable):
    keys = "id"
    owner = "stewards"
    tags: ClassVar = {"domain": "sales"}
    grants: ClassVar = {"readers": ["SELECT", "MODIFY"]}
    schema: ClassVar = {"id": "bigint", "email": {"type": "string", "tags": {"pii": "email"}}}
    masks: ClassVar = {"email": "main.sec.mask_email"}
    row_filter = "main.sec.region_filter"


def controls() -> dict[str, str]:
    config = with_task_resources(CONFIG, [task_resource(T, Orders.declaration.options)])
    desired = desired_state(config, environment="free", today=TODAY)
    return {c.id: c.value for c in desired.controls}


def test_table_attributes_become_desired_controls() -> None:
    assert controls() == {
        "column_tag:main.sales.orders:email:pii": "email",
        "grant:main.sales.orders:group-a:MODIFY": "",
        "grant:main.sales.orders:group-a:SELECT": "",
        "mask:main.sales.orders:email": "main.sec.mask_email",
        "row_filter:main.sales.orders:row_filter": "main.sec.region_filter",
        "tag:main.sales.orders:domain": "sales",
        "tag:main.sales.orders:owner": "stewards",
    }


def test_the_plan_applies_tags_grants_masks_and_filters() -> None:
    config = with_task_resources(CONFIG, [task_resource(T, Orders.declaration.options)])
    desired = desired_state(config, environment="free", today=TODAY)
    plan = plan_governance(desired, {T: LiveResource(tags={"domain": "sales"})})
    assert [o.sql for o in plan.operations] == [
        "ALTER TABLE `main`.`sales`.`orders` SET TAGS ('owner' = 'stewards')",
        "ALTER TABLE `main`.`sales`.`orders` ALTER COLUMN `email` SET TAGS ('pii' = 'email')",
        "GRANT MODIFY ON TABLE `main`.`sales`.`orders` TO `group-a`",
        "GRANT SELECT ON TABLE `main`.`sales`.`orders` TO `group-a`",
        "ALTER TABLE `main`.`sales`.`orders` ALTER COLUMN `email` SET MASK `main`.`sec`.`mask_email`",
        "ALTER TABLE `main`.`sales`.`orders` SET ROW FILTER `main`.`sec`.`region_filter` ON ()",
    ]
    assert plan.unavailable == ()
    live = LiveResource(
        masks=("email",),
        mask_values={"email": "main.sec.mask_email"},
        row_filters=("x",),
        row_filter_value="main.sec.region_filter",
        tags={"domain": "sales", "owner": "stewards"},
        column_tags={"email:pii": "email", "id:system.x": "y", "id:legacy": "1"},
        grants=frozenset({("group-a", "SELECT"), ("group-a", "MODIFY")}),
    )
    assert plan_governance(desired, {T: live}).is_noop
    audit = audit_governance(desired, {T: live})
    assert {row.control.id: row.state for row in audit.controls}["column_tag:main.sales.orders:email:pii"] == "verified"
    assert [e.id for e in audit.external] == ["column_tag:main.sales.orders:id:legacy"]


@pytest.mark.parametrize(
    ("attributes", "message"),
    [
        ({"tags": {"bad key": "x"}}, "invalid tag keys"),
        ({"grants": {"readers": ["select"]}}, "invalid grant"),
        ({"masks": {"missing": "f"}}, r"masks name columns that are not in schema: \['missing'\]"),
        ({"schema": {"id": {"type": "bigint", "tags": {"x": 1}}}}, "tags must be a mapping of text to text"),
        ({"owner": 3}, "owner and row_filter must be text"),
    ],
)
def test_invalid_governance_attributes_fail_when_the_class_is_created(
    attributes: dict[str, object], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        type("Broken", (MergeTable,), {"keys": "id", "schema": {"id": "bigint"}, **attributes})


def test_project_tasks_join_the_declared_resources(tmp_path: Path) -> None:
    path = tmp_path / "catalogs/main/sales/orders.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(TASK), encoding="utf-8")
    graph = load_graph(tmp_path)
    (resource,) = task_resources(graph)
    assert resource.object == next(o.physical for o in graph.outputs if o.name == T)
    assert (resource.owner, dict(resource.column_tags)) == ("stewards", {"email": {"pii": "email"}})
    twice = parse_config({"version": 1, "resource": [{"object": resource.object}]})
    with pytest.raises(GovernanceConfigError, match="declared both"):
        with_task_resources(twice, [resource])


def test_the_adapter_reads_column_tags() -> None:
    def run(sql: str) -> Sequence[Mapping[str, Any]]:
        if "column_tags" in sql:
            return [{"column_name": "email", "tag_name": "pii", "tag_value": "email"}]
        return [{"comment": None}] if "information_schema.tables" in sql else []

    live = read_resource(run, ResolvedResource(T, "table", managed=True, classification="unclassified"))
    assert live.column_tags == {"email:pii": "email"}
    assert LiveResource.from_dict(live.to_dict()).column_tags == {"email:pii": "email"}


def test_the_governance_commands_take_a_project(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "catalogs/main/sales/orders.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(TASK), encoding="utf-8")
    config = tmp_path / "governance.toml"
    config.write_text(
        'version = 1\n[principals.stewards]\nfree = "group-b"\n[principals.readers]\nfree = "group-a"\n',
        encoding="utf-8",
    )
    physical = next(o.physical for o in load_graph(tmp_path).outputs if o.name == T)
    live = tmp_path / "live.json"
    live.write_text(json.dumps({physical: {"exists": True}}), encoding="utf-8")
    (tmp_path / "none.env").write_text("", encoding="utf-8")
    args = ["--json", "--env", "free", "--env-file", str(tmp_path / "none.env"), "governance", "plan"]
    options = ["--config", str(config), "--project", str(tmp_path), "--live", str(live)]
    assert main([*args, *options]) == EXIT_OK
    plan = json.loads(capsys.readouterr().out)
    assert {o["control"] for o in plan["operations"]} >= {f"column_tag:{physical}:email:pii", f"tag:{physical}:domain"}
    assert {o["control"] for o in plan["operations"]} >= {f"mask:{physical}:email"}
    assert plan["unavailable"] == []

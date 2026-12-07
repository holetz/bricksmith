"""The publish plan: staged targets of a run, publication groups, run-report checks and the record's round trip."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ConfigError, PlanError, UsageError
from bricksmith.plan import Plan, PlanEntry, Selection, Target
from bricksmith.publish import (
    ALL,
    DestinationRecord,
    PublishRecord,
    build_publish_plan,
    load_groups,
    load_min_retention_days,
    parse_groups,
)
from bricksmith.runner import RunReport, TaskResult

if TYPE_CHECKING:
    from pathlib import Path


def entry(task_id: str, *targets: Target, action: str = "run") -> PlanEntry:
    return PlanEntry(task_id, action, "selected", "root", "table", "tables.py", "Cls", targets=targets)


def staged(name: str, *, protected: bool = False) -> Target:
    return Target(name, f"lab.shop_wip.{name}", ("overwrite",), protected, staged_from=f"lab.shop.{name}")


PLAN = Plan(
    Selection(staging=(("catalog", ""), ("schema_suffix", "_wip"))),
    "graph",
    (
        entry("lab.shop.orders", staged("orders")),
        entry("lab.shop.totals", staged("totals", protected=True), staged("totals_stability")),
        entry("lab.shop.skipped", staged("skipped"), action="skip"),
    ),
)


def report(**states: str) -> RunReport:
    results = tuple(TaskResult(task_id, state) for task_id, state in states.items())
    return RunReport(PLAN.fingerprint, dry_run=False, concurrency=1, results=results)


def test_without_a_group_every_staged_target_of_a_running_task_publishes() -> None:
    plan = build_publish_plan(PLAN)
    assert plan.group == ALL
    assert [(d.consumed, d.staging, d.task_id) for d in plan.destinations] == [
        ("lab.shop.orders", "lab.shop_wip.orders", "lab.shop.orders"),
        ("lab.shop.totals", "lab.shop_wip.totals", "lab.shop.totals"),
        ("lab.shop.totals_stability", "lab.shop_wip.totals_stability", "lab.shop.totals"),
    ]
    assert plan.destinations[1].protected
    assert plan.to_dict()["plan_fingerprint"] == PLAN.fingerprint


def test_a_plan_with_no_staged_target_is_refused() -> None:
    unstaged = Plan(Selection(), "graph", (entry("lab.shop.orders", Target("orders", "lab.shop.orders", ("x",))),))
    with pytest.raises(PlanError, match="not a staged plan"):
        build_publish_plan(unstaged)


def test_a_group_selects_by_consumed_name_or_logical_name() -> None:
    groups = {"core": ("lab.shop.tot*",), "one": ("orders",)}
    assert [d.consumed for d in build_publish_plan(PLAN, group="core", groups=groups).destinations] == [
        "lab.shop.totals",
        "lab.shop.totals_stability",
    ]
    assert [d.consumed for d in build_publish_plan(PLAN, group="one", groups=groups).destinations] == [
        "lab.shop.orders"
    ]


def test_an_undeclared_or_empty_group_is_refused() -> None:
    with pytest.raises(UsageError, match="no publication group 'nightly'"):
        build_publish_plan(PLAN, group="nightly", groups={"core": ("x",)})
    with pytest.raises(UsageError, match="matches no staged table"):
        build_publish_plan(PLAN, group="core", groups={"core": ("other.*",)})


def test_a_member_whose_task_did_not_succeed_refuses_the_whole_group() -> None:
    ok = report(**{"lab.shop.orders": "succeeded", "lab.shop.totals": "succeeded"})
    assert len(build_publish_plan(PLAN, report=ok).destinations) == 3
    failed = report(**{"lab.shop.orders": "succeeded", "lab.shop.totals": "failed"})
    with pytest.raises(PlanError, match=r"whole or not at all.*lab\.shop\.totals"):
        build_publish_plan(PLAN, report=failed)
    assert build_publish_plan(PLAN, report=failed, group="one", groups={"one": ("orders",)}).destinations


def test_a_report_of_another_plan_or_a_dry_run_is_refused() -> None:
    with pytest.raises(PlanError, match="another plan"):
        build_publish_plan(PLAN, report=RunReport("other", dry_run=False, concurrency=1, results=()))
    with pytest.raises(PlanError, match="dry run"):
        build_publish_plan(PLAN, report=RunReport(PLAN.fingerprint, dry_run=True, concurrency=1, results=()))


def test_groups_are_read_from_bricksmith_toml(tmp_path: Path) -> None:
    assert load_groups(tmp_path) == {}
    (tmp_path / "bricksmith.toml").write_text('[publish.groups]\ndaily = ["lab.shop.*", "orders"]\n', encoding="utf-8")
    assert load_groups(tmp_path) == {"daily": ("lab.shop.*", "orders")}


@pytest.mark.parametrize(
    ("table", "match"),
    [
        ({"group": {}}, "unknown keys group"),
        ({"groups": ["x"]}, "groups must be a table"),
        ({"groups": {"daily": []}}, "one or more"),
        ({"groups": {"daily": ["ok", 3]}}, "one or more"),
        ([], "must be a table"),
    ],
)
def test_a_malformed_publish_table_is_refused(table: object, match: str) -> None:
    with pytest.raises(ConfigError, match=match):
        parse_groups(table)


def test_the_record_round_trips_and_refuses_an_unknown_version() -> None:
    record = PublishRecord(
        "fp",
        "daily",
        "rolled_back",
        (
            DestinationRecord("lab.shop.a", "lab.shop_wip.a", "t", 4, "restored"),
            DestinationRecord("lab.shop.b", "lab.shop_wip.b", "t", None, "undo_failed", "boom", "DROP TABLE b"),
        ),
        "swap failed",
    )
    assert PublishRecord.from_json(record.to_json()) == record
    assert record.with_destination(0, state="published").destinations[0].state == "published"
    data = record.to_dict()
    data["version"] = 99
    with pytest.raises(PlanError, match="unsupported publish record version"):
        PublishRecord.from_dict(data)


def test_the_minimum_retention_is_read_from_bricksmith_toml(tmp_path: Path) -> None:
    assert load_min_retention_days(tmp_path) is None
    (tmp_path / "bricksmith.toml").write_text('[publish.groups]\ndaily = ["orders"]\n', encoding="utf-8")
    assert load_min_retention_days(tmp_path) is None
    (tmp_path / "bricksmith.toml").write_text("[publish]\nmin_retention_days = 7\n", encoding="utf-8")
    assert load_min_retention_days(tmp_path) == 7
    assert load_groups(tmp_path) == {}


@pytest.mark.parametrize("value", ["0", "-1", '"7"', "true", "1.5"])
def test_a_minimum_retention_that_is_not_whole_days_is_refused(tmp_path: Path, value: str) -> None:
    (tmp_path / "bricksmith.toml").write_text(f"[publish]\nmin_retention_days = {value}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="whole number of days"):
        load_min_retention_days(tmp_path)

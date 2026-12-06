"""Primary-key and registry-constraint checks in the write plan and on the executor; synthetic data only."""
# ruff: noqa: PT018 - dense assertions in synthetic tests

from __future__ import annotations

from typing import Any

import pytest

from bricksmith.registry.constraints import ColumnConstraint, table_constraints
from bricksmith.registry.model import parse_registry
from bricksmith.storage import SparkTableIO, WriteCheckError, WritePlan, parse_write_spec, plan_write
from tests.unit.storage.test_executor import Fake, frame, mutations

T = "main.s.t"
SCHEMA = [{"name": "id", "type": "bigint"}, {"name": "code", "type": "string"}, {"name": "v", "type": "int"}]
COLUMNS = ["id", "code", "v"]


def options(strategy: str, **extra: object) -> dict[str, object]:
    return {"write": strategy, "schema": SCHEMA, "primary_key": ["id"], **extra}


def checks(plan: WritePlan) -> list[str]:
    return [s.description for s in plan.steps if s.kind == "check"]


def plan(strategy: str, *, exists: bool = False, constraints: tuple[ColumnConstraint, ...] = (), **extra: object):  # noqa: ANN201
    spec = parse_write_spec(options(strategy, **extra), strategy)
    return plan_write(
        T,
        spec,
        operation=strategy,
        input_columns=COLUMNS,
        target_columns=COLUMNS if exists else None,
        partition_values=[{"v": 1}],
        column_constraints=constraints,
    )


STRATEGIES = [
    ("overwrite", {}),
    ("static_refresh", {}),
    ("replace_partitions", {"partition_by": ["v"]}),
    ("append", {"allow_duplicates": True}),
    ("append", {"keys": ["code"]}),
    ("merge", {"keys": ["code"]}),
]


@pytest.mark.parametrize(("strategy", "extra"), STRATEGIES)
@pytest.mark.parametrize("exists", [False, True])
def test_every_table_strategy_checks_the_primary_key_before_it_mutates(
    strategy: str, extra: dict[str, Any], *, exists: bool
) -> None:
    planned = plan(strategy, exists=exists, **extra)
    assert "no null primary key in the input" in checks(planned)
    assert "primary key is unique in the input" in checks(planned)
    kinds = [s.kind for s in planned.steps]
    assert max(i for i, k in enumerate(kinds) if k == "check") < min(i for i, k in enumerate(kinds) if k == "mutate")


def test_a_key_equal_to_the_primary_key_is_checked_once() -> None:
    planned = plan("merge", keys=["id"])
    assert checks(planned) == ["no null keys in the input", "keys are unique in the input"]


def test_overwrite_checks_the_primary_key_even_when_keys_name_it() -> None:
    assert "primary key is unique in the input" in checks(plan("overwrite", keys=["id"]))


def test_the_opt_out_removes_the_primary_key_checks() -> None:
    assert checks(plan("overwrite", enforce_primary_key=False)) == []


def test_a_table_without_a_primary_key_adds_no_check() -> None:
    spec = parse_write_spec({"write": "overwrite", "schema": SCHEMA}, "overwrite")
    assert plan_write(T, spec, operation="overwrite", input_columns=COLUMNS).steps[0].kind != "check"


def test_scd2_skips_a_key_that_spans_generated_columns() -> None:
    extra = {"keys": ["id"], "tracked": ["v"], "effective": "v"}
    spec = parse_write_spec(options("scd2", primary_key=["id", "valid_from"], **extra), "scd2")
    planned = plan_write(T, spec, operation="scd2", input_columns=COLUMNS)
    assert "no null primary key in the input" not in checks(planned)


def test_registry_constraints_become_pre_write_checks_with_an_opt_out() -> None:
    constraint = ColumnConstraint("code", "registry check on code: in('A')", "`code` IN ('A')")
    planned = plan("overwrite", constraints=(constraint, ColumnConstraint("gone", "x", "`gone` > 1")))
    step = next(s for s in planned.steps if s.description == constraint.description)
    assert step.kind == "check" and "NOT coalesce(`code` IN ('A'), true)" in step.sql
    assert not any(s.description == "x" for s in planned.steps)
    assert constraint.description not in checks(
        plan("overwrite", constraints=(constraint,), enforce_registry_constraints=False)
    )


def test_a_violation_on_the_executor_fails_before_any_mutation() -> None:
    spark = Fake({T: COLUMNS}, counts={"GROUP BY": 2})
    io = SparkTableIO(spark)
    with pytest.raises(WriteCheckError, match="primary key is unique"):
        io.write(T, frame(spark, columns=COLUMNS), operation="overwrite", options=options("overwrite"))
    assert mutations(spark) == []
    io.write(
        T,
        frame(spark, columns=COLUMNS),
        operation="overwrite",
        options=options("overwrite", enforce_primary_key=False),
    )
    assert mutations(spark)


def test_registry_constraint_violation_fails_before_any_mutation() -> None:
    registry = parse_registry(
        {
            "version": 1,
            "columns": [{"name": "code", "type": "string", "checks": ["in('A', 'B')"]}],
            "tables": {T: {"columns": {"code": {}}}},
        }
    )
    assert [c.expr for c in table_constraints(registry, T, COLUMNS)] == ["`code` IN ('A', 'B')"]
    spark = Fake({T: COLUMNS}, counts={"NOT coalesce(`code`": 1})
    io = SparkTableIO(spark, registry=registry, registry_tables={T: T})
    with pytest.raises(WriteCheckError, match="registry check on code"):
        io.write(T, frame(spark, columns=COLUMNS), operation="overwrite", options=options("overwrite"))
    assert mutations(spark) == []

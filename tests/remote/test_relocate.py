"""Table relocation on the selected workspace with throwaway tables in test-owned schemas."""
# ruff: noqa: S608 - SQL over test-owned tables

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.evolution.relocate import (
    DONE,
    PENDING,
    Journal,
    RelocationBlockedError,
    apply_relocation,
    parse_relocation_map,
    plan_live,
)
from bricksmith.preflight import create_owned_schema, remove_owned_schema, unique_schema_name

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from bricksmith.clients import Clients
    from bricksmith.context import ExecutionContext


@pytest.fixture
def second_schema(remote_context: ExecutionContext, remote_clients: Clients) -> Iterator[str]:
    """A second test-owned schema in the same catalog, removed afterwards with whatever it holds."""
    catalog = remote_context.catalog or ""
    name = unique_schema_name(remote_context.schema_prefix or "bricksmith_ci")
    workspace = remote_clients.workspace()
    create_owned_schema(workspace, catalog, name)
    try:
        yield name
    finally:
        leftovers = remove_owned_schema(workspace, catalog, name)
        if leftovers:
            sys.stderr.write("LEFTOVERS: " + "; ".join(leftovers) + "\n")
            pytest.fail("cleanup incomplete: " + "; ".join(leftovers), pytrace=False)


def _history(spark: Any, name: str) -> list[int]:  # noqa: ANN401
    return sorted(int(r["version"]) for r in spark.sql(f"DESCRIBE HISTORY {name}").collect())


def _count(spark: Any, name: str) -> int:  # noqa: ANN401
    return int(spark.sql(f"SELECT COUNT(*) FROM {name}").collect()[0][0])


def test_rename_in_place_and_move_across_schemas_keep_history_and_resume(
    remote_context: ExecutionContext, remote_clients: Clients, test_schema: str, second_schema: str, tmp_path: Path
) -> None:
    spark = remote_clients.spark()
    workspace = remote_clients.workspace()
    catalog = remote_context.catalog or ""
    orders, items = f"{catalog}.{test_schema}.orders", f"{catalog}.{test_schema}.items"
    for name in (orders, items):
        spark.sql(f"CREATE TABLE {name} (id INT, note STRING) COMMENT 'synthetic table'")
        spark.sql(f"INSERT INTO {name} VALUES (1, 'a'), (2, 'b')")
        spark.sql(f"INSERT INTO {name} VALUES (3, 'c')")
    before = {name: _history(spark, name) for name in (orders, items)}
    renamed, moved = f"{catalog}.{test_schema}.orders_v2", f"{catalog}.{second_schema}.items"
    relocation = parse_relocation_map({"moves": {orders: renamed, items: moved}})
    journal_path = tmp_path / "moves.journal.json"

    plan = plan_live(spark, relocation, workspace=workspace, journal=Journal.read(journal_path))
    assert plan.jobs_checked
    assert plan.running == ()
    assert [(s.state, s.rows) for s in plan.steps] == [(PENDING, 3), (PENDING, 3)]
    assert spark.catalog.tableExists(orders)

    # The first move alone, as if the run stopped after it; the second run resumes from the journal.
    first = parse_relocation_map({"moves": {orders: renamed}})
    apply_relocation(spark, plan_live(spark, first, workspace=workspace), Journal.read(journal_path))
    resumed = plan_live(spark, relocation, workspace=workspace, journal=Journal.read(journal_path))
    assert [s.state for s in resumed.steps] == [DONE, PENDING]
    ran = apply_relocation(spark, resumed, Journal.read(journal_path))
    assert [s.target for s in ran] == [moved]

    assert not spark.catalog.tableExists(orders)
    assert not spark.catalog.tableExists(items)
    assert _count(spark, renamed) == 3
    assert _count(spark, moved) == 3
    assert set(before[orders]) <= set(_history(spark, renamed))
    assert set(before[items]) <= set(_history(spark, moved))
    again = plan_live(spark, relocation, workspace=workspace, journal=Journal.read(journal_path))
    assert [s.state for s in again.steps] == [DONE, DONE]
    assert apply_relocation(spark, again, Journal.read(journal_path)) == ()


def test_a_cross_catalog_move_without_allow_copy_is_refused(
    remote_context: ExecutionContext, remote_clients: Clients, test_schema: str
) -> None:
    spark = remote_clients.spark()
    catalog = remote_context.catalog or ""
    source = f"{catalog}.{test_schema}.kept"
    spark.sql(f"CREATE TABLE {source} (id INT)")
    relocation = parse_relocation_map({"moves": {source: f"other_{catalog}.{test_schema}.kept"}})
    plan = plan_live(spark, relocation, workspace=remote_clients.workspace())
    with pytest.raises(RelocationBlockedError, match="allow_copy"):
        apply_relocation(spark, plan, Journal())
    assert spark.catalog.tableExists(source)

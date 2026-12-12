"""The cost table statements on the selected workspace: billed usage with attribution, and the wasted runs.

Both statements run through a serverless SQL warehouse against ``system.billing`` and ``system.lakeflow``, read only;
nothing is written to the workspace. The rows are shaped by the same functions the :class:`CostUsageTable` task uses
and checked against its schemas. A workspace whose identity cannot read the billing tables records the proof as
unsupported (a skip that names why) instead of passing it. No host, profile, identity or id is written anywhere.
"""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

import pytest

from bricksmith.billing import probe, tables
from bricksmith.billing.probe import AVAILABLE
from bricksmith.costs import collect
from bricksmith.costs.attribution import UNATTRIBUTED
from bricksmith.monitor.stability.sql import SqlRunner
from bricksmith.tasks.cost_usage import SCHEMAS

if TYPE_CHECKING:
    from bricksmith.clients import Clients

DAYS = 7
TAG_KEYS = ("project", "cost_center")
KINDS = ("job:", "warehouse:", "tag:")


def _warehouse(clients: Clients) -> str:
    """Return the id of a serverless SQL warehouse of the selected workspace."""
    found = [w for w in clients.workspace().warehouses.list() if getattr(w, "enable_serverless_compute", False)]
    assert found, "the selected workspace has no serverless SQL warehouse"
    return str(found[0].id)


@pytest.fixture(scope="module")
def runner(remote_clients: Clients) -> SqlRunner:
    sql = SqlRunner(remote_clients.workspace(), _warehouse(remote_clients), poll_seconds=1.0, timeout_seconds=600)
    for table in (tables.USAGE, tables.LIST_PRICES, tables.JOB_RUN_TIMELINE):
        answer = probe(sql, table)
        if answer.state != AVAILABLE:
            sys.stderr.write(f"PROOF unsupported: {table} is {answer.state}\n")
            pytest.skip(f"unsupported: {table} is {answer.state} on the selected workspace ({answer.reason[:120]})")
    return sql


def test_the_usage_statement_runs_and_every_row_is_attributed(runner: SqlRunner) -> None:
    now = datetime.now(UTC)
    raw = runner.run(collect.usage_sql(DAYS, TAG_KEYS))
    rows = collect.usage_rows(raw, resources={"jobs": {}, "warehouses": {}}, tag_keys=TAG_KEYS, collected_at=now)
    assert len(rows) == len(raw)
    columns = list(SCHEMAS["usage_daily"])
    for row in rows:
        assert list(row) == columns
        assert isinstance(row["usage_date"], date)
        assert row["attribution"] == UNATTRIBUTED or row["attribution"].startswith(KINDS)
        assert row["effective_cost"] is None
    sys.stderr.write(
        f"PROOF usage_daily rows={len(rows)} unattributed={sum(r['attribution'] == UNATTRIBUTED for r in rows)}\n"
    )


def test_a_declared_job_attributes_its_rows(runner: SqlRunner) -> None:
    now = datetime.now(UTC)
    raw = [row for row in runner.run(collect.usage_sql(DAYS, TAG_KEYS)) if row.get("job_id")]
    if not raw:
        pytest.skip("unsupported: no job usage in the window to attribute")
    job = str(raw[0]["job_id"])
    rows = collect.usage_rows(raw, resources={"jobs": {job: "declared"}}, tag_keys=TAG_KEYS, collected_at=now)
    mine = [r for r in rows if r["resource_id"] == job]
    assert mine
    assert {r["attribution"] for r in mine} == {"job:declared"}


def test_the_wasted_statement_runs_and_prices_failed_runs(runner: SqlRunner) -> None:
    now = datetime.now(UTC)
    raw = runner.run(collect.wasted_sql(DAYS))
    rows = collect.wasted_rows(raw, collected_at=now)
    assert len(rows) == len(raw)
    for row in rows:
        assert list(row) == list(SCHEMAS["wasted"])
        assert row["result_state"] in collect.FAILED_RESULTS
    sys.stderr.write(f"PROOF wasted rows={len(rows)}\n")

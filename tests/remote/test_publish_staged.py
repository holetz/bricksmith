"""Staged publication on the selected workspace: staged run, gate, hold, release, publish, undo, rollback, discard.

The shipped commands are the system under test, driven through the CLI on the explicit free context with a tiny
synthetic project written at test time. Consumed tables live in the test-owned schema and staging tables in
``<schema>_staging``; both schemas are removed afterwards and the removal is verified.
"""
# ruff: noqa: S608 - SQL over test-owned tables

from __future__ import annotations

import json
import sys
import textwrap
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION
from bricksmith.preflight import remove_owned_schema
from bricksmith.runner import run_entrypoint
from bricksmith.storage import SparkTableIO
from tests.fixtures.remote import dotenv_path

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from bricksmith.clients import Clients
    from bricksmith.context import ExecutionContext

TASKS = """
from bricksmith.tasks import OverwriteTable

DDL = "id INT, note STRING"


class RawOrders(OverwriteTable):
    schema = {"id": "int", "note": "string"}

    def build(self, ctx):
        return ctx.io.spark.createDataFrame([(1, "new"), (2, None), (3, "new")], DDL)


class OrderTotals(OverwriteTable):
    schema = {"id": "int", "note": "string"}
    reads = ("raw_orders",)

    def build(self, ctx):
        return ctx.read("raw_orders").where("id < 3")
"""
SEED = ("seed-a", "seed-b")


class Env:
    """One test's project, tables and command helpers on the selected workspace."""

    def __init__(self, context: ExecutionContext, clients: Clients, schema: str, root: Path) -> None:
        self.context, self.clients, self.root = context, clients, root
        self.spark: Any = clients.spark()
        self.catalog = context.catalog or ""
        self.schema = schema
        self.staging_schema = f"{schema}_staging"
        self.raw = f"{self.catalog}.{schema}.raw_orders"
        self.totals = f"{self.catalog}.{schema}.order_totals"
        self.raw_wip = f"{self.catalog}.{self.staging_schema}.raw_orders"
        self.totals_wip = f"{self.catalog}.{self.staging_schema}.order_totals"
        source = root / "catalogs" / self.catalog / schema / "tables.py"
        source.parent.mkdir(parents=True)
        source.write_text(textwrap.dedent(TASKS), encoding="utf-8")
        env_file = dotenv_path()
        self.env = ["--env", "free", *(["--env-file", str(env_file)] if env_file else [])]
        self.project = ["--project", str(root)]
        self.seed()

    def seed(self) -> None:
        """Create both consumed tables with two versions each, so a restore has somewhere to go."""
        for name in (self.raw, self.totals):
            self.spark.sql(f"CREATE TABLE {name} (id INT, note STRING)")
            self.spark.sql(f"INSERT INTO {name} VALUES (10, '{SEED[0]}')")
            self.spark.sql(f"INSERT INTO {name} VALUES (11, '{SEED[1]}')")

    def cli(self, *args: str) -> int:
        """Run ``bricksmith <args>`` on the explicit free context."""
        command, *rest = args
        if command == "publish" and rest and rest[0] in {"release", "discard", "rollback"}:
            return main([command, rest[0], *self.env, *rest[1:]])
        return main([command, *self.env, *rest])

    def stage(self) -> Path:
        """Plan and apply a staged run of both tasks; return the plan file."""
        plan = self.root / "staged.json"
        assert self.cli("run", "plan", *self.project, "--stage", "--out", str(plan)) == EXIT_OK
        report = str(self.root / "run.json")
        run = [*self.env, *self.project, "--plan", str(plan), "--no-input-check", "--report", report]
        assert run_entrypoint(run, table_io=SparkTableIO(self.spark)) == EXIT_OK
        return plan

    def rows(self, name: str) -> list[tuple[int, str | None]]:
        return sorted((int(r["id"]), r["note"]) for r in self.spark.table(name).collect())

    def version(self, name: str) -> int:
        return max(int(r["version"]) for r in self.spark.sql(f"DESCRIBE HISTORY {name}").collect())

    def gate(self, column: str) -> Path:
        """Write a gate over both consumed tables checking ``column`` for nulls and judge the staging tables."""
        declaration = self.root / f"gate_{column}.toml"
        tables = f'["{self.raw}", "{self.totals}"]'
        declaration.write_text(
            f'name = "orders"\n\n[[gate]]\nname = "orders"\ntables = {tables}\n\n'
            f'[[gate.check]]\nkind = "nullability"\ncolumns = ["{column}"]\n',
            encoding="utf-8",
        )
        report = self.root / f"gate_{column}.json"
        options = ["--declaration", str(declaration), "--report-out", str(report)]
        code = self.cli("quality", "gate", *self.project, *options)
        assert code in {EXIT_OK, EXIT_VALIDATION}
        return report


@pytest.fixture
def staging_schema(remote_context: ExecutionContext, remote_clients: Clients, test_schema: str) -> Iterator[str]:
    """The schema the staged run creates; removed after the test, and the removal is verified."""
    name = f"{test_schema}_staging"
    yield name
    leftovers = remove_owned_schema(remote_clients.workspace(), remote_context.catalog or "", name)
    if leftovers:
        sys.stderr.write("LEFTOVERS: " + "; ".join(leftovers) + "\n")
        pytest.fail("cleanup incomplete: " + "; ".join(leftovers), pytrace=False)


@pytest.fixture
def env(
    remote_context: ExecutionContext, remote_clients: Clients, test_schema: str, staging_schema: str, tmp_path: Path
) -> Env:
    del staging_schema  # requested for its teardown
    return Env(remote_context, remote_clients, test_schema, tmp_path)


def test_a_staged_run_leaves_the_consumed_tables_alone(env: Env) -> None:
    before = {t: (env.rows(t), env.version(t)) for t in (env.raw, env.totals)}

    env.stage()

    assert {t: (env.rows(t), env.version(t)) for t in (env.raw, env.totals)} == before
    assert env.rows(env.raw_wip) == [(1, "new"), (2, None), (3, "new")]
    assert env.rows(env.totals_wip) == [(1, "new"), (2, None)]
    assert json.loads((env.root / "run.json").read_text(encoding="utf-8"))

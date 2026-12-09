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
from bricksmith.errors import EXIT_OK, EXIT_RUN_FAILED, EXIT_VALIDATION
from bricksmith.preflight import remove_owned_schema
from bricksmith.publish import cli as publish_cli
from bricksmith.publish.spark import SparkPublisher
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

    def publish(self, plan: Path, *options: str) -> int:
        """Run ``bricksmith publish --plan <plan> <options>`` on the project."""
        return self.cli("publish", *self.project, "--plan", str(plan), *options)

    def held(self, plan: Path) -> tuple[Path, Path, Path]:
        """Judge the staged tables with a gate that fails on the null note and hold the group; return the files."""
        report = self.gate("note")
        assert _json(report)["verdict"] == "held"
        hold, notify = self.root / "hold.json", self.root / "notices.jsonl"
        gated = ["--gate-report", str(report), "--hold", str(hold), "--notify", str(notify)]
        assert self.publish(plan, *gated, "--apply") == EXIT_VALIDATION
        return report, hold, notify


def _json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _notices(path: Path) -> list[str]:
    return [json.loads(line)["kind"] for line in path.read_text(encoding="utf-8").splitlines()]


class FailingSecondSwap(SparkPublisher):
    """The real publisher, except that the second swap raises before it changes anything."""

    def __init__(self, spark: Any) -> None:  # noqa: ANN401 - a Spark session
        super().__init__(spark)
        self.swaps = 0

    def swap(self, staging: str, consumed: str) -> None:
        self.swaps += 1
        if self.swaps == 2:
            msg = f"injected failure publishing {consumed}"
            raise RuntimeError(msg)
        super().swap(staging, consumed)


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
def publish_staged_env(
    remote_context: ExecutionContext, remote_clients: Clients, test_schema: str, staging_schema: str, tmp_path: Path
) -> Env:
    del staging_schema  # requested for its teardown
    return Env(remote_context, remote_clients, test_schema, tmp_path)


def test_a_staged_run_leaves_the_consumed_tables_alone(publish_staged_env: Env) -> None:
    before = {
        t: (publish_staged_env.rows(t), publish_staged_env.version(t))
        for t in (publish_staged_env.raw, publish_staged_env.totals)
    }

    publish_staged_env.stage()

    assert {
        t: (publish_staged_env.rows(t), publish_staged_env.version(t))
        for t in (publish_staged_env.raw, publish_staged_env.totals)
    } == before
    assert publish_staged_env.rows(publish_staged_env.raw_wip) == [(1, "new"), (2, None), (3, "new")]
    assert publish_staged_env.rows(publish_staged_env.totals_wip) == [(1, "new"), (2, None)]
    assert json.loads((publish_staged_env.root / "run.json").read_text(encoding="utf-8"))


def test_a_held_group_publishes_only_after_release(publish_staged_env: Env) -> None:
    plan = publish_staged_env.stage()
    seeded = {t: publish_staged_env.rows(t) for t in (publish_staged_env.raw, publish_staged_env.totals)}

    report, hold, notify = publish_staged_env.held(plan)

    assert _json(hold)["state"] == "held"
    assert _notices(notify) == ["held"]
    assert {t: publish_staged_env.rows(t) for t in (publish_staged_env.raw, publish_staged_env.totals)} == seeded
    assert publish_staged_env.rows(publish_staged_env.raw_wip) == [(1, "new"), (2, None), (3, "new")]

    release = ["--hold", str(hold), "--by", "test-reviewer", "--reason", "null notes are expected here"]
    assert (
        publish_staged_env.cli("publish", "release", *publish_staged_env.project, *release, "--notify", str(notify))
        == EXIT_OK
    )
    assert _json(hold)["state"] == "released"

    record = publish_staged_env.root / "record.json"
    gated = ["--gate-report", str(report), "--hold", str(hold), "--notify", str(notify)]
    assert publish_staged_env.publish(plan, *gated, "--apply", "--out", str(record)) == EXIT_OK

    assert _json(record)["outcome"] == "published"
    assert publish_staged_env.rows(publish_staged_env.raw) == [(1, "new"), (2, None), (3, "new")]
    assert publish_staged_env.rows(publish_staged_env.totals) == [(1, "new"), (2, None)]
    assert _json(hold)["state"] == "published"
    assert _notices(notify) == ["held", "released", "published"]


def test_an_injected_swap_failure_undoes_the_group(publish_staged_env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    plan = publish_staged_env.stage()
    before = {
        t: (publish_staged_env.rows(t), publish_staged_env.version(t))
        for t in (publish_staged_env.raw, publish_staged_env.totals)
    }
    monkeypatch.setattr(publish_cli, "publisher_factory", lambda _context: FailingSecondSwap(publish_staged_env.spark))
    record = publish_staged_env.root / "record.json"

    assert publish_staged_env.publish(plan, "--apply", "--out", str(record)) == EXIT_RUN_FAILED

    written = _json(record)
    assert written["outcome"] == "rolled_back"
    assert "injected failure" in written["error"]
    states = {d["consumed"]: d["state"] for d in written["destinations"]}
    first, second = (d["consumed"] for d in written["destinations"])
    assert states == {first: "restored", second: "unchanged"}
    recorded = {d["consumed"]: d["previous_version"] for d in written["destinations"]}
    assert recorded == {t: v for t, (_, v) in before.items()}
    assert {t: publish_staged_env.rows(t) for t in (publish_staged_env.raw, publish_staged_env.totals)} == {
        t: rows for t, (rows, _) in before.items()
    }
    assert publish_staged_env.version(second) == before[second][1]
    assert publish_staged_env.version(first) > before[first][1]  # the swap and the restore are versions of their own


def test_rollback_returns_a_published_group_to_the_recorded_versions(publish_staged_env: Env) -> None:
    plan = publish_staged_env.stage()
    seeded_raw, seeded_version = (
        publish_staged_env.rows(publish_staged_env.raw),
        publish_staged_env.version(publish_staged_env.raw),
    )
    publish_staged_env.spark.sql(
        f"DROP TABLE {publish_staged_env.totals}"
    )  # a destination that did not exist before the publication
    record = publish_staged_env.root / "record.json"

    assert publish_staged_env.publish(plan, "--apply", "--out", str(record)) == EXIT_OK
    assert _json(record)["outcome"] == "published"
    assert publish_staged_env.rows(publish_staged_env.totals) == [(1, "new"), (2, None)]
    recorded = {d["consumed"]: d["previous_version"] for d in _json(record)["destinations"]}
    assert recorded == {publish_staged_env.raw: seeded_version, publish_staged_env.totals: None}

    assert publish_staged_env.cli("publish", "rollback", str(record), *publish_staged_env.project, "--apply") == EXIT_OK

    states = {d["consumed"]: d["state"] for d in _json(record)["destinations"]}
    assert (_json(record)["outcome"], states) == (
        "rolled_back",
        {publish_staged_env.raw: "restored", publish_staged_env.totals: "dropped"},
    )
    assert publish_staged_env.rows(publish_staged_env.raw) == seeded_raw
    assert not publish_staged_env.spark.catalog.tableExists(publish_staged_env.totals)


def test_a_discarded_group_drops_its_staging_tables_only(publish_staged_env: Env) -> None:
    plan = publish_staged_env.stage()
    before = {
        t: (publish_staged_env.rows(t), publish_staged_env.version(t))
        for t in (publish_staged_env.raw, publish_staged_env.totals)
    }
    _, hold, _ = publish_staged_env.held(plan)

    decision = ["--hold", str(hold), "--by", "test-reviewer", "--reason", "the staged notes are wrong"]
    assert publish_staged_env.cli("publish", "discard", *publish_staged_env.project, *decision, "--apply") == EXIT_OK

    assert _json(hold)["state"] == "discarded"
    assert not publish_staged_env.spark.catalog.tableExists(publish_staged_env.raw_wip)
    assert not publish_staged_env.spark.catalog.tableExists(publish_staged_env.totals_wip)
    assert {
        t: (publish_staged_env.rows(t), publish_staged_env.version(t))
        for t in (publish_staged_env.raw, publish_staged_env.totals)
    } == before


def test_a_short_table_retention_refuses_the_publication_before_any_swap(
    publish_staged_env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = publish_staged_env.stage()
    publish_staged_env.spark.sql(
        f"ALTER TABLE {publish_staged_env.raw} "
        "SET TBLPROPERTIES ('delta.deletedFileRetentionDuration' = 'interval 1 days')"
    )
    before = {
        t: (publish_staged_env.rows(t), publish_staged_env.version(t))
        for t in (publish_staged_env.raw, publish_staged_env.totals)
    }
    (publish_staged_env.root / "bricksmith.toml").write_text("[publish]\nmin_retention_days = 2\n", encoding="utf-8")
    record = publish_staged_env.root / "record.json"
    capsys.readouterr()  # only the publication's own output is judged

    assert publish_staged_env.publish(plan, "--apply", "--out", str(record)) == EXIT_VALIDATION

    refusal = "".join(capsys.readouterr())
    assert f"{publish_staged_env.raw} (1 days)" in refusal  # read from the table's own properties
    assert publish_staged_env.totals not in refusal  # Delta's defaults (30 and 7 days) pass the declared 2
    assert not record.exists()
    assert {
        t: (publish_staged_env.rows(t), publish_staged_env.version(t))
        for t in (publish_staged_env.raw, publish_staged_env.totals)
    } == before

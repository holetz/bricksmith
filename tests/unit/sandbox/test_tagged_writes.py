"""Writes of a run on the sandbox target carry the owner tag; other runs are unchanged (synthetic project, fakes)."""

# ruff: noqa: PT018 - dense assertions in synthetic tests

from __future__ import annotations

import json
import textwrap
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import ConfigError
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, apply_plan
from bricksmith.sandbox.tag import today_utc
from bricksmith.storage import SparkTableIO, WriteProvenance
from bricksmith.storage.provenance import USER_METADATA_CONF
from tests.unit.storage.test_executor import Fake, Result, frame, opts
from tests.unit.storage.test_provenance import Conf

if TYPE_CHECKING:
    from pathlib import Path

TAG = {"owner": "ana", "change": "feature-x", "expires": "2026-03-24"}
STAMP = WriteProvenance("main.sales.raw", "run-1", "plan-1", "rev-1")


class Spy(InMemoryTableIO):
    def __init__(self) -> None:
        super().__init__()
        self.seen: list[dict[str, Any]] = []

    def write(self, physical: str, data: object, *, operation: str, options: Any = None) -> None:  # noqa: ANN401
        self.seen.append(dict(options or {}))
        super().write(physical, data, operation=operation)


class Recording(Fake):
    def __init__(self, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        super().__init__(*args, **kwargs)
        self.conf = Conf(self.log)
        self.texts: list[str] = []
        self.metadata: dict[str, str | None] = {}

    def sql(self, text: str) -> Result:
        self.texts.append(text)
        self.metadata[text] = self.conf.values.get(USER_METADATA_CONF)
        return super().sql(text)

    def tagging(self) -> list[str]:
        return [t for t in self.texts if "bricksmith.sandbox." in t]


def _project(root: Path, sandbox: str = '[sandbox]\ntarget = "dev"\nttl_days = 5\n') -> Path:
    path = root / "catalogs/main/sales/raw.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        textwrap.dedent(
            """
            from bricksmith.tasks import Task

            class Raw(Task):
                outputs = "raw_orders"

                def run(self, ctx):
                    ctx.write("raw_orders", [1])
            """
        ),
        encoding="utf-8",
    )
    toml = sandbox + '\n[targets.dev]\nschema_prefix = "dev_"\n\n[targets.prod]\n'
    (root / "bricksmith.toml").write_text(toml, encoding="utf-8")
    return root


def _run(root: Path, execution: ExecutionContext) -> Spy:
    graph = load_graph(root)
    spy = Spy()
    apply_plan(build_plan(graph), graph, project_root=root, execution=execution, table_io=spy, revision="abc")
    return spy


def test_a_sandbox_run_passes_the_owner_tag_with_every_write(tmp_path: Path) -> None:
    execution = ExecutionContext(environment="test", bundle_target="dev", naming={"user": "ana", "branch": "fx"})
    spy = _run(_project(tmp_path), execution)
    expires = (today_utc() + timedelta(days=5)).isoformat()
    assert spy.seen[0]["sandbox"] == {"owner": "ana", "change": "fx", "expires": expires}
    assert spy.seen[0]["provenance"]["revision"] == "abc"


def test_other_targets_and_projects_without_a_sandbox_carry_no_tag(tmp_path: Path) -> None:
    root = _project(tmp_path)
    for target in ("prod", None):
        spy = _run(root, ExecutionContext(environment="test", bundle_target=target, naming={"user": "ana"}))
        assert "sandbox" not in spy.seen[0]


def test_a_sandbox_run_without_owner_is_refused_before_any_write(tmp_path: Path) -> None:
    root = _project(tmp_path)
    graph = load_graph(root)
    spy = Spy()
    with pytest.raises(ConfigError, match="BRICKSMITH_USER"):
        apply_plan(
            build_plan(graph), graph, project_root=root, table_io=spy,
            execution=ExecutionContext(environment="test", bundle_target="dev"),
        )  # fmt: skip
    assert spy.seen == []


def test_a_dry_run_on_the_sandbox_needs_no_owner(tmp_path: Path) -> None:
    root = _project(tmp_path)
    graph = load_graph(root)
    report = apply_plan(
        build_plan(graph), graph, project_root=root, table_io=Spy(), dry_run=True,
        execution=ExecutionContext(environment="test", bundle_target="dev"),
    )  # fmt: skip
    assert report.dry_run


def test_the_spark_backend_stores_the_tag_as_properties_and_in_the_commit_metadata() -> None:
    spark = Recording({"t": ["id", "v"]})
    SparkTableIO(spark).write(
        "t", frame(spark), operation="merge", options=opts(provenance=STAMP.to_dict(), sandbox=TAG)
    )
    [statement] = spark.tagging()
    assert statement.startswith("ALTER TABLE `t` SET TBLPROPERTIES (")
    for key, value in TAG.items():
        assert f"'bricksmith.sandbox.{key}' = '{value}'" in statement
    merge = next(t for t in spark.texts if t.startswith("MERGE"))
    metadata = json.loads(spark.metadata[merge] or "{}")["bricksmith"]
    assert metadata["sandbox"] == TAG and metadata["task"] == STAMP.task
    assert WriteProvenance.from_metadata(spark.metadata[merge]) == STAMP
    assert spark.conf.values == {}


def test_a_view_is_tagged_with_alter_view_and_a_function_is_not_tagged() -> None:
    spark = Recording()
    io = SparkTableIO(spark)
    io.write("v", "SELECT 1 AS id", operation="view", options={"write": "view", "sandbox": TAG})
    assert [t.split(" (", 1)[0] for t in spark.tagging()] == ["ALTER VIEW `v` SET TBLPROPERTIES"]
    spark.texts.clear()
    io.write("f", "1", operation="function", options={"write": "function", "returns": "INT", "sandbox": TAG})
    assert spark.tagging() == []


def test_a_write_without_a_tag_sets_no_sandbox_property() -> None:
    spark = Recording({"t": ["id", "v"]})
    SparkTableIO(spark).write("t", frame(spark), operation="merge", options=opts(provenance=STAMP.to_dict()))
    assert spark.tagging() == []
    merge = next(t for t in spark.texts if t.startswith("MERGE"))
    assert spark.metadata[merge] == STAMP.to_metadata()

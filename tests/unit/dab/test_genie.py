"""Genie spaces as code on synthetic projects written to ``tmp_path``; no Spark, no workspace."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.dab import ResourceSet, build_resources
from bricksmith.dab.genie import (
    MAX_BENCHMARKS,
    MAX_STRING,
    Benchmark,
    ColumnConfig,
    ExampleSql,
    GenieSpaceSpec,
    JoinSpec,
    TableSource,
    benchmark_id_keys,
    benchmark_keys,
    render_space,
    space_id,
)
from bricksmith.dab.jobs import Findings
from bricksmith.graph import load_graph

if TYPE_CHECKING:
    from pathlib import Path

TASKS = {
    "catalogs/main/sales/orders.py": """
        from bricksmith.tasks import Task
        class Orders(Task):
            outputs = "orders"
            def run(self, ctx): ...
    """,
    "catalogs/main/sales/customers.py": """
        from bricksmith.tasks import Task
        class Customers(Task):
            outputs = "customers"
            def run(self, ctx): ...
    """,
    "catalogs/main/sales/pair.py": """
        from bricksmith.tasks import Task
        class Pair(Task):
            outputs = ["left_side", "right_side"]
            def run(self, ctx): ...
    """,
}

SPACE_FILE = """
    from bricksmith.dab.genie import (
        Benchmark, ColumnConfig, ExampleSql, GenieSpaceSpec, JoinSpec, TableSource,
    )

    SALES = GenieSpaceSpec(
        key="sales",
        title="Sales questions",
        warehouse_id="${var.warehouse_id}",
        description="Orders and customers.",
        sources=(
            TableSource(task="main.sales.orders", columns=(
                ColumnConfig("status", "Order state", synonyms=("state", "stage", "state")),
                ColumnConfig("amount", format_assistance=True),
            )),
            TableSource(task="main.sales.customers", description="One row per customer"),
            TableSource(identifier="ref.shared.calendar"),
        ),
        instructions=("Answer in the project currency.", "Prefer the orders table."),
        examples=(ExampleSql("How many orders?", "SELECT COUNT(*)\\nFROM orders"),),
        joins=(JoinSpec("main.sales.orders", "main.sales.customers", "`orders`.`cid` = `customers`.`cid`"),),
        functions=("ref.shared.fiscal_quarter",),
        sample_questions=("What sold last week?", "Who are the top customers?"),
        benchmarks=(Benchmark("Order count", "SELECT COUNT(*) FROM main.sales.orders"),),
    )
"""

BASE = '[tasks]\nroot = "catalogs"\n'


def project(root: Path, toml: str = "", files: dict[str, str] | None = None) -> Path:
    for relative, text in {**TASKS, **(files or {})}.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    (root / "bricksmith.toml").write_text(BASE + textwrap.dedent(toml), encoding="utf-8")
    return root


def declared(root: Path) -> Path:
    return project(
        root,
        '[bundle]\ngenie_spaces = ["genie/sales.py"]\n[mappings.catalogs]\nmain = "dev_main"\n',
        {"genie/sales.py": SPACE_FILE},
    )


def body(root: Path) -> dict[str, Any]:
    assembly = build_resources(root)
    assert assembly.ok, [item.text() for item in assembly.errors]
    return json.loads(assembly.resources.genie_spaces[0].serialized_space)


def render(root: Path, spec: GenieSpaceSpec) -> tuple[Any, list[str]]:
    findings = Findings()
    resource = render_space(spec, load_graph(root), findings)
    return resource, [f"{item.code}: {item.message}" for item in findings.items]


def spec(**changes: Any) -> GenieSpaceSpec:  # noqa: ANN401 - field overrides for one declaration
    base: dict[str, Any] = {
        "key": "s",
        "title": "T",
        "warehouse_id": "w",
        "sources": (TableSource(identifier="a.b.c"),),
    }
    return GenieSpaceSpec(**{**base, **changes})


def test_declaration_renders_a_versioned_body_with_physical_names(tmp_path: Path) -> None:
    root = declared(tmp_path)
    document = body(root)
    assert document["version"] == 2
    tables = document["data_sources"]["tables"]
    assert [t["identifier"] for t in tables] == [
        "dev_main.sales.customers",
        "dev_main.sales.orders",
        "ref.shared.calendar",
    ]
    columns = tables[1]["column_configs"]
    assert [c["column_name"] for c in columns] == ["amount", "status"]
    assert columns[1]["synonyms"] == ["stage", "state"]
    assert columns[0]["enable_format_assistance"] is True
    resource = build_resources(root).resources.genie_spaces[0]
    assert (resource.key, resource.title, resource.warehouse_id) == ("sales", "Sales questions", "${var.warehouse_id}")


def test_instructions_examples_joins_and_questions_are_rendered_and_sorted(tmp_path: Path) -> None:
    document = body(declared(tmp_path))
    instructions = document["instructions"]
    assert len(instructions["text_instructions"]) == 1
    assert instructions["text_instructions"][0]["content"] == [
        "Answer in the project currency.",
        "Prefer the orders table.",
    ]
    assert instructions["example_question_sqls"][0]["sql"] == ["SELECT COUNT(*)\n", "FROM orders"]
    join = instructions["join_specs"][0]
    assert join["left"] == {"identifier": "dev_main.sales.orders", "alias": "orders"}
    assert join["sql"][1] == "--rt=FROM_RELATIONSHIP_TYPE_MANY_TO_ONE--"
    assert instructions["sql_functions"][0]["identifier"] == "ref.shared.fiscal_quarter"
    ids = [q["id"] for q in document["config"]["sample_questions"]]
    assert ids == sorted(ids)
    assert document["benchmarks"]["questions"][0]["answer"] == [
        {"format": "SQL", "content": ["SELECT COUNT(*) FROM main.sales.orders"]}
    ]
    every = [
        item["id"]
        for group in (
            document["config"]["sample_questions"],
            instructions["text_instructions"],
            instructions["example_question_sqls"],
            instructions["sql_functions"],
            instructions["join_specs"],
            document["benchmarks"]["questions"],
        )
        for item in group
    ]
    assert len(every) == len(set(every))
    assert all(len(i) == 32 and i == i.lower() and int(i, 16) >= 0 for i in every)


def test_rendering_twice_is_byte_identical_and_survives_a_snapshot_round_trip(tmp_path: Path) -> None:
    root = declared(tmp_path)
    first = build_resources(root).resources
    second = build_resources(root).resources
    assert first.genie_spaces[0].serialized_space == second.genie_spaces[0].serialized_space
    assert first.to_json() == second.to_json()
    assert ResourceSet.from_json(first.to_json()) == first
    assert first.fingerprint == second.fingerprint


def test_ids_come_from_content_not_order() -> None:
    assert space_id("s", "text", "a") == space_id("s", "text", "a")
    assert space_id("s", "text", "a") != space_id("s", "text", "b")
    assert space_id("s", "text", "a") != space_id("t", "text", "a")


def test_declaration_order_does_not_change_the_body(tmp_path: Path) -> None:
    root = tmp_path
    project(root)
    a = spec(
        sample_questions=("one", "two"), sources=(TableSource(identifier="a.b.c"), TableSource(identifier="a.b.d"))
    )
    b = spec(
        sample_questions=("two", "one"), sources=(TableSource(identifier="a.b.d"), TableSource(identifier="a.b.c"))
    )
    (first, _), (second, _) = render(root, a), render(root, b)
    assert first.serialized_space == second.serialized_space


def test_a_task_with_several_outputs_needs_one_chosen(tmp_path: Path) -> None:
    root = project(tmp_path)
    _, errors = render(root, spec(sources=(TableSource(task="main.sales.pair"),)))
    assert any("genie_source" in e and "output" in e for e in errors)
    resource, errors = render(root, spec(sources=(TableSource(task="main.sales.pair", output="right_side"),)))
    assert not errors
    assert json.loads(resource.serialized_space)["data_sources"]["tables"][0]["identifier"] == "main.sales.right_side"


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"sources": ()}, "genie_source"),
        ({"sources": (TableSource(task="main.sales.nope"),)}, "genie_source"),
        ({"sources": (TableSource(task="main.sales.orders", identifier="a.b.c"),)}, "genie_source"),
        ({"sources": (TableSource(identifier="not_three_parts"),)}, "genie_source"),
        ({"sources": (TableSource(identifier="a.b.c"), TableSource(identifier="a.b.c"))}, "genie_duplicate"),
        ({"title": " "}, "genie_empty"),
        ({"warehouse_id": ""}, "genie_empty"),
        ({"key": "1 bad"}, "genie_key"),
        ({"description": "x" * 16_385}, "genie_limit"),
        ({"instructions": ("x" * (MAX_STRING + 1),)}, "genie_limit"),
        ({"sample_questions": ("same", "same")}, "genie_duplicate"),
        ({"examples": (ExampleSql("q", "SELECT 1"), ExampleSql("q", "SELECT 1"))}, "genie_duplicate"),
        ({"joins": (JoinSpec("a.b.c", "x.y.z", "1 = 1"),)}, "genie_join"),
        ({"joins": (JoinSpec("a.b.c", "a.b.c", "1 = 1", relationship="SOME"),)}, "genie_join"),
        ({"functions": ("nope",)}, "genie_source"),
        (
            {"benchmarks": tuple(Benchmark(f"q{n}", "SELECT 1") for n in range(MAX_BENCHMARKS + 1))},
            "genie_limit",
        ),
        (
            {"sources": (TableSource(identifier="a.b.c", columns=(ColumnConfig("x"), ColumnConfig("x"))),)},
            "genie_duplicate",
        ),
    ],
)
def test_declarations_that_break_api_limits_fail(tmp_path: Path, changes: dict[str, Any], code: str) -> None:
    root = project(tmp_path)
    resource, errors = render(root, spec(**changes))
    assert resource is None
    assert any(error.startswith(code) for error in errors), errors


def test_bad_declaration_files_are_findings_not_crashes(tmp_path: Path) -> None:
    files = {
        "genie/broken.py": "raise RuntimeError('boom')\n",
        "genie/empty.py": "X = 1\n",
        "genie/sales.py": textwrap.dedent(SPACE_FILE),
        "genie/twin.py": textwrap.dedent(SPACE_FILE).replace("Sales questions", "Other title"),
    }
    names = [
        "genie/broken.py",
        "genie/empty.py",
        "genie/missing.py",
        "../outside.py",
        "genie/sales.py",
        "genie/twin.py",
    ]
    root = project(tmp_path, f"[bundle]\ngenie_spaces = {json.dumps(names)}\n", files)
    codes = [(item.code, item.subject) for item in build_resources(root).errors]
    assert ("genie_load", "genie/broken.py") in codes
    assert ("genie_load", "genie/empty.py") in codes
    assert ("genie_load", "genie/missing.py") in codes
    assert ("genie_load", "../outside.py") in codes
    assert ("genie_duplicate", "sales") in codes


def test_target_filter_and_cli_report_spaces(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = declared(tmp_path)
    text = (
        (root / "genie/sales.py").read_text(encoding="utf-8").replace('key="sales",', 'key="sales", targets=("prod",),')
    )
    (root / "genie/sales.py").write_text(text, encoding="utf-8")
    assert len(build_resources(root, target="prod").resources.genie_spaces) == 1
    assert build_resources(root, target="dev").resources.genie_spaces == ()
    assert main(["bundle", "validate", "--project", str(root), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["genie_spaces"] == 1
    assert main(["bundle", "resources", "--project", str(root), "--target", "prod"]) == 0
    assert "genie_space sales" in capsys.readouterr().out


def test_adapter_adds_a_native_genie_space(tmp_path: Path) -> None:
    pytest.importorskip("databricks.bundles")
    from databricks.bundles.core import Bundle  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    from bricksmith.dab import load_resources  # noqa: PLC0415

    root = declared(tmp_path)
    native: Any = load_resources(Bundle(target="dev"), root)
    space = native.genie_spaces["sales"]
    assert space.title == "Sales questions"
    assert str(space.warehouse_id) == "${var.warehouse_id}"
    assert json.loads(space.serialized_space)["version"] == 2
    again: Any = load_resources(Bundle(target="dev"), root)
    assert again.genie_spaces["sales"].serialized_space == space.serialized_space


def _ids(root: Path, **changes: Any) -> dict[str, str]:  # noqa: ANN401 - field overrides for one declaration
    resource, errors = render(root, spec(**changes))
    assert not errors
    questions = json.loads(resource.serialized_space)["benchmarks"]["questions"]
    return {q["question"][0]: q["id"] for q in questions}


def test_benchmark_id_survives_edits_and_reordering(tmp_path: Path) -> None:
    root = project(tmp_path)
    first = _ids(
        root, benchmarks=(Benchmark("How many orders?", "SELECT 1", id="orders"), Benchmark("Top?", "SELECT 2"))
    )
    edited = _ids(
        root, benchmarks=(Benchmark("Top?", "SELECT 2"), Benchmark("Order count", "SELECT COUNT(*)", id="orders"))
    )
    assert first["How many orders?"] == edited["Order count"]
    assert first["Top?"] == edited["Top?"]  # without an id the content hash is unchanged


def test_benchmark_ids_are_validated_and_unique(tmp_path: Path) -> None:
    root = project(tmp_path)
    _, errors = render(root, spec(benchmarks=(Benchmark("q", "SELECT 1", id="1 bad"),)))
    assert any(e.startswith("genie_benchmark") for e in errors)
    twice = (Benchmark("a", "SELECT 1", id="same"), Benchmark("b", "SELECT 2", id="same"))
    _, errors = render(root, spec(benchmarks=twice))
    assert any(e.startswith("genie_duplicate") for e in errors)


def test_benchmark_keys_use_the_id_else_the_question() -> None:
    declared_spec = spec(benchmarks=(Benchmark("a", "SELECT 1", id="k"), Benchmark("b", "SELECT 2")))
    assert benchmark_keys(declared_spec) == {"a": "k", "b": "b"}


def test_benchmark_id_keys_match_the_rendered_ids(tmp_path: Path) -> None:
    declared_spec = spec(benchmarks=(Benchmark("a", "SELECT 1", id="k"), Benchmark("b", "SELECT 2")))
    resource, errors = render(project(tmp_path), declared_spec)
    assert errors == []
    rendered = {q["id"] for q in json.loads(resource.serialized_space)["benchmarks"]["questions"]}
    assert benchmark_id_keys(declared_spec).keys() == rendered
    assert sorted(benchmark_id_keys(declared_spec).values()) == ["b", "k"]

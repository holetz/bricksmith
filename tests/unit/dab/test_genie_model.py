"""The full Genie agent model: SQL expressions, parameterized queries, Agent mode sources, uids and kept fields."""

from __future__ import annotations

import json
from typing import Any

import pytest

from bricksmith.dab.genie import (
    Benchmark,
    ColumnConfig,
    ExampleSql,
    ExtraField,
    GenieSpaceSpec,
    JoinSpec,
    McpConnection,
    QueryParameter,
    SampleQuestion,
    SqlExpression,
    SqlFilter,
    SqlFunction,
    SqlMeasure,
    TableSource,
    parse_path,
    path_of,
    render_space,
)
from bricksmith.dab.jobs import Findings
from bricksmith.graph import TaskGraph

UID_A = "0" * 31 + "a"
UID_B = "0" * 31 + "b"


def spec(**changes: Any) -> GenieSpaceSpec:  # noqa: ANN401 - field overrides for one declaration
    base: dict[str, Any] = {
        "key": "s",
        "title": "T",
        "warehouse_id": "w",
        "sources": (TableSource(identifier="a.b.orders"),),
    }
    return GenieSpaceSpec(**{**base, **changes})


def render(item: GenieSpaceSpec) -> tuple[dict[str, Any] | None, list[str]]:
    findings = Findings()
    resource = render_space(item, TaskGraph(), findings)
    codes = [f"{finding.code}: {finding.message}" for finding in findings.items]
    return (json.loads(resource.serialized_space) if resource else None), codes


def ok(item: GenieSpaceSpec) -> dict[str, Any]:
    body, codes = render(item)
    assert body is not None, codes
    return body


def test_sql_expressions_render_sorted_with_their_fields() -> None:
    body = ok(
        spec(
            filters=(SqlFilter("orders.amount > 1000", "high value", synonyms=("big", "big", "large")),),
            expressions=(SqlExpression("order_year", "YEAR(orders.day)", "year", instruction="Use for trends"),),
            measures=(SqlMeasure("revenue", "SUM(orders.amount)"), SqlMeasure("orders", "COUNT(*)")),
        )
    )
    snippets = body["instructions"]["sql_snippets"]
    assert snippets["filters"][0] == {
        "id": snippets["filters"][0]["id"],
        "sql": ["orders.amount > 1000"],
        "display_name": "high value",
        "synonyms": ["big", "large"],
    }
    assert snippets["expressions"][0]["alias"] == "order_year"
    assert snippets["expressions"][0]["instruction"] == ["Use for trends"]
    ids = [item["id"] for item in snippets["measures"]]
    assert ids == sorted(ids)
    assert {item["alias"] for item in snippets["measures"]} == {"revenue", "orders"}


def test_parameterized_query_renders_parameters_in_order() -> None:
    example = ExampleSql(
        "Sales in a region",
        "SELECT SUM(amount) FROM a.b.orders WHERE region = :region AND day >= :since",
        parameters=(
            QueryParameter("region", description="The region", default=("North",)),
            QueryParameter("since", "DATE"),
        ),
    )
    entry = ok(spec(examples=(example,)))["instructions"]["example_question_sqls"][0]
    assert entry["parameters"] == [
        {
            "name": "region",
            "type_hint": "STRING",
            "description": ["The region"],
            "default_value": {"values": ["North"]},
        },
        {"name": "since", "type_hint": "DATE"},
    ]


@pytest.mark.parametrize(
    ("parameter", "sql"),
    [
        (QueryParameter("1bad"), "SELECT :1bad"),
        (QueryParameter("region"), "SELECT 1"),
        (QueryParameter("region"), "SELECT x::region"),
        (QueryParameter("region", "string"), "SELECT :region"),
    ],
)
def test_bad_parameters_are_findings(parameter: QueryParameter, sql: str) -> None:
    body, codes = render(spec(examples=(ExampleSql("q", sql, parameters=(parameter,)),)))
    assert body is None
    assert any(code.startswith("genie_parameter") for code in codes)


def test_repeated_parameter_is_a_finding() -> None:
    example = ExampleSql("q", "SELECT :a", parameters=(QueryParameter("a"), QueryParameter("a")))
    assert any(code.startswith("genie_parameter") for code in render(spec(examples=(example,)))[1])


def test_metric_views_mcp_connections_and_column_exclude() -> None:
    body = ok(
        spec(
            sources=(TableSource(identifier="a.b.orders", columns=(ColumnConfig("notes", exclude=True),)),),
            metric_views=(TableSource(identifier="a.b.revenue_metrics", description="KPIs"),),
            mcp_connections=(
                McpConnection("zeta"),
                McpConnection("alpha", "Use for tickets", ("write", "delete", "write")),
            ),
        )
    )
    sources = body["data_sources"]
    assert sources["tables"][0]["column_configs"] == [{"column_name": "notes", "exclude": True}]
    assert sources["metric_views"] == [{"identifier": "a.b.revenue_metrics", "description": ["KPIs"]}]
    assert sources["mcp_connections"] == [
        {"connection_name": "alpha", "guidance": "Use for tickets", "disabled_tools": ["delete", "write"]},
        {"connection_name": "zeta"},
    ]


def test_a_metric_view_alone_is_a_source_and_joins_reach_it() -> None:
    join = JoinSpec("a.b.m", "a.b.c", "`m`.`k` = `c`.`k`", instruction="Use for KPIs", left_alias="mv")
    body = ok(
        spec(sources=(TableSource(identifier="a.b.c"),), metric_views=(TableSource(identifier="a.b.m"),), joins=(join,))
    )
    entry = body["instructions"]["join_specs"][0]
    assert entry["left"] == {"identifier": "a.b.m", "alias": "mv"}
    assert entry["right"] == {"identifier": "a.b.c", "alias": "c"}
    assert entry["instruction"] == ["Use for KPIs"]
    assert ok(spec(sources=(), metric_views=(TableSource(identifier="a.b.m"),)))["data_sources"]["tables"] == []
    assert render(spec(sources=()))[0] is None


def test_a_table_declared_as_table_and_metric_view_is_a_duplicate() -> None:
    codes = render(spec(metric_views=(TableSource(identifier="a.b.orders"),)))[1]
    assert any(code.startswith("genie_duplicate") for code in codes)


def test_uids_are_rendered_verbatim() -> None:
    body = ok(
        spec(
            instructions=("Be brief.",),
            instructions_uid=UID_A,
            sample_questions=(SampleQuestion("What sold?", UID_B), "Plain question"),
            functions=(SqlFunction("a.b.f", "1" * 32), "a.b.g"),
            benchmarks=(Benchmark("Count", "SELECT 1", id="count", uid="2" * 32),),
        )
    )
    assert body["instructions"]["text_instructions"][0]["id"] == UID_A
    assert UID_B in {item["id"] for item in body["config"]["sample_questions"]}
    assert "1" * 32 in {item["id"] for item in body["instructions"]["sql_functions"]}
    assert body["benchmarks"]["questions"][0]["id"] == "2" * 32


@pytest.mark.parametrize(
    "changes",
    [
        {"examples": (ExampleSql("q", "SELECT 1", uid="NOT-HEX"),)},
        {"filters": (SqlFilter("x > 1", uid="abc"),)},
    ],
)
def test_malformed_uids_are_findings(changes: dict[str, Any]) -> None:
    assert any(code.startswith("genie_uid") for code in render(spec(**changes))[1])


def test_a_uid_shared_across_kinds_is_a_duplicate() -> None:
    changes = {"examples": (ExampleSql("q", "SELECT 1", uid=UID_A),), "filters": (SqlFilter("x > 1", uid=UID_A),)}
    assert any(code.startswith("genie_duplicate") for code in render(spec(**changes))[1])


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"filters": (SqlFilter(" "),)}, "genie_snippet"),
        ({"measures": (SqlMeasure("bad alias", "SUM(x)"),)}, "genie_snippet"),
        ({"mcp_connections": (McpConnection(""),)}, "genie_mcp"),
        ({"mcp_connections": (McpConnection("a"), McpConnection("a"))}, "genie_mcp"),
    ],
)
def test_bad_snippets_and_connections_are_findings(changes: dict[str, Any], code: str) -> None:
    body, codes = render(spec(**changes))
    assert body is None
    assert any(item.startswith(code) for item in codes), codes


def test_extra_fields_are_placed_at_their_path() -> None:
    body = ok(
        spec(
            examples=(ExampleSql("q", "SELECT 1", uid=UID_A),),
            extra=(
                ExtraField("data_sources.volumes", '[{"identifier": "a.b.files"}]'),
                ExtraField("data_sources.tables[a.b.orders].row_filter", '"x > 1"'),
                ExtraField(f"instructions.example_question_sqls[{UID_A}].origin", '{"by": "ui"}'),
                ExtraField("agent_mode", "true"),
            ),
        )
    )
    assert body["data_sources"]["volumes"] == [{"identifier": "a.b.files"}]
    assert body["data_sources"]["tables"][0]["row_filter"] == "x > 1"
    assert body["instructions"]["example_question_sqls"][0]["origin"] == {"by": "ui"}
    assert body["agent_mode"] is True


@pytest.mark.parametrize(
    "extra",
    [
        ExtraField("data_sources.tables", "[]"),  # a modeled field
        ExtraField("instructions.example_question_sqls[x].question", '["q"]'),  # modeled inside an item
        ExtraField("data_sources.tables[missing.table.name].x", "1"),  # no such item
        ExtraField("version.x", "1"),  # the parent is not an object
        ExtraField("data_sources.volumes", "not json"),
        ExtraField("data_sources..x", "1"),
        ExtraField("data_sources.tables[a.b.orders]", "{}"),  # a selector on the last segment
    ],
)
def test_bad_extra_fields_are_findings(extra: ExtraField) -> None:
    body, codes = render(spec(extra=(extra,)))
    assert body is None
    assert any(code.startswith("genie_extra") for code in codes), codes


def test_paths_parse_and_join_back() -> None:
    path = "data_sources.tables[c.s.t].column_configs[day].x"
    segments = parse_path(path)
    assert segments == [("data_sources", None), ("tables", "c.s.t"), ("column_configs", "day"), ("x", None)]
    assert path_of(segments) == path


def test_full_model_renders_byte_identically_twice() -> None:
    item = spec(
        metric_views=(TableSource(identifier="a.b.m"),),
        filters=(SqlFilter("x > 1", "big"),),
        measures=(SqlMeasure("n", "COUNT(*)"),),
        mcp_connections=(McpConnection("c"),),
        examples=(ExampleSql("q", "SELECT :p", parameters=(QueryParameter("p"),)),),
    )
    first, second = Findings(), Findings()
    one = render_space(item, TaskGraph(), first)
    two = render_space(item, TaskGraph(), second)
    assert one is not None
    assert two is not None
    assert one.serialized_space == two.serialized_space

"""Import a deployed Genie agent into a declaration: round trip, kept fields, refusals, normalization, source."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from bricksmith.dab.genie import ExtraField, GenieSpaceSpec, render_space
from bricksmith.dab.genie_import import default_key, differences, import_space, to_python
from bricksmith.dab.jobs import Findings
from bricksmith.graph import TaskGraph


def uid(n: int) -> str:
    return f"{n:032x}"


#: A synthetic agent in the canonical form the renderer writes: arrays sorted, text split after each newline.
BODY: dict[str, Any] = {
    "version": 2,
    "config": {"sample_questions": [{"id": uid(1), "question": ["What sold last week?"]}]},
    "data_sources": {
        "tables": [
            {
                "identifier": "shop.sales.customers",
                "column_configs": [
                    {"column_name": "name", "enable_entity_matching": True},
                    {"column_name": "notes", "exclude": True},
                ],
            },
            {
                "identifier": "shop.sales.orders",
                "description": ["One row per order\n", "including returns"],
                "column_configs": [
                    {"column_name": "day", "description": ["Order day"], "enable_format_assistance": True},
                    {"column_name": "region", "synonyms": ["area", "zone"]},
                ],
            },
        ],
        "metric_views": [{"identifier": "shop.sales.kpis", "description": ["Revenue KPIs"]}],
        "mcp_connections": [
            {"connection_name": "tickets", "guidance": "Use for support tickets", "disabled_tools": ["delete"]}
        ],
    },
    "instructions": {
        "text_instructions": [{"id": uid(2), "content": ["Answer in the shop currency.\n", "Round to cents."]}],
        "example_question_sqls": [
            {
                "id": uid(3),
                "question": ["Sales in a region"],
                "sql": ["SELECT SUM(amount)\n", "FROM shop.sales.orders\n", "WHERE region = :region"],
                "usage_guidance": ["Use for one region"],
                "parameters": [
                    {
                        "name": "region",
                        "type_hint": "STRING",
                        "description": ["The region"],
                        "default_value": {"values": ["North"]},
                    }
                ],
            }
        ],
        "sql_functions": [{"id": uid(4), "identifier": "shop.sales.fiscal_quarter"}],
        "join_specs": [
            {
                "id": uid(5),
                "left": {"identifier": "shop.sales.orders", "alias": "o"},
                "right": {"identifier": "shop.sales.customers", "alias": "customers"},
                "sql": ["`o`.`cid` = `customers`.`cid`", "--rt=FROM_RELATIONSHIP_TYPE_MANY_TO_ONE--"],
                "comment": ["Orders to customers"],
                "instruction": ["Use for customer details"],
            }
        ],
        "sql_snippets": {
            "filters": [
                {"id": uid(6), "sql": ["orders.amount > 1000"], "display_name": "big orders", "synonyms": ["large"]}
            ],
            "expressions": [
                {"id": uid(7), "alias": "order_year", "sql": ["YEAR(orders.day)"], "instruction": ["Year trends"]}
            ],
            "measures": [{"id": uid(8), "alias": "revenue", "sql": ["SUM(orders.amount)"], "display_name": "revenue"}],
        },
    },
    "benchmarks": {
        "questions": [
            {"id": uid(9), "question": ["Order count"], "answer": [{"format": "SQL", "content": ["SELECT COUNT(*)"]}]}
        ]
    },
}

RESPONSE: dict[str, Any] = {
    "space_id": "abc123",
    "title": "Shop sales",
    "description": "Sales questions",
    "warehouse_id": "0123456789abcdef",
    "parent_path": "/Workspace/Shared/genie",
    "serialized_space": json.dumps(BODY),
}


def rendered(spec: GenieSpaceSpec) -> dict[str, Any]:
    findings = Findings()
    resource = render_space(spec, TaskGraph(), findings)
    assert resource is not None, [item.text() for item in findings.items]
    return json.loads(resource.serialized_space)


def imported(document: dict[str, Any], key: str | None = None) -> tuple[GenieSpaceSpec | None, list[str]]:
    findings = Findings()
    spec = import_space(document, findings, key)
    return spec, [f"{item.code}: {item.message}" for item in findings.items]


def test_round_trip_renders_the_same_body() -> None:
    spec, codes = imported(RESPONSE)
    assert codes == []
    assert spec is not None
    assert rendered(spec) == BODY
    assert (spec.key, spec.title, spec.warehouse_id) == ("shop_sales", "Shop sales", "0123456789abcdef")
    assert (spec.description, spec.parent_path) == ("Sales questions", "/Workspace/Shared/genie")


def test_a_bare_body_imports_with_defaults() -> None:
    spec, codes = imported(BODY, key="shop")
    assert codes == []
    assert spec is not None
    assert (spec.key, spec.title, spec.warehouse_id) == ("shop", "shop", "${var.warehouse_id}")


def test_unknown_fields_are_kept_reported_and_rendered_back() -> None:
    body = copy.deepcopy(BODY)
    body["data_sources"]["volumes"] = [{"identifier": "shop.files.manuals"}]
    body["data_sources"]["tables"][1]["column_configs"][0]["get_example_values"] = True
    body["instructions"]["example_question_sqls"][0]["parameters"][0]["required"] = False
    body["agents"] = {"subagents": [{"space_id": "x"}]}
    spec, codes = imported(body, key="shop")
    assert spec is not None
    assert sorted(extra.path for extra in spec.extra) == [
        "agents",
        "data_sources.tables[shop.sales.orders].column_configs[day].get_example_values",
        "data_sources.volumes",
        f"instructions.example_question_sqls[{uid(3)}].parameters[region].required",
    ]
    assert len(codes) == 4
    assert all(code.startswith("genie_import_unknown") for code in codes)
    assert rendered(spec) == body


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda b: b.update(version=1), "version"),
        (lambda b: b["instructions"]["text_instructions"].append({"id": uid(20), "content": ["x"]}), "more than one"),
        (lambda b: b["instructions"]["join_specs"][0]["sql"].pop(), "--rt="),
        (lambda b: b["benchmarks"]["questions"][0]["answer"].clear(), "one SQL answer"),
        (lambda b: b["data_sources"]["tables"].append({"description": ["no identifier"]}), "has no id"),
        (lambda b: b.update(config=[]), "must be an object"),
    ],
)
def test_shapes_the_model_cannot_hold_are_refused(change: Any, message: str) -> None:  # noqa: ANN401 - a mutator
    body = copy.deepcopy(BODY)
    change(body)
    spec, codes = imported(body, key="shop")
    assert spec is None
    assert any(code.startswith("genie_import_shape") and message in code for code in codes), codes


def test_invalid_serialized_json_is_refused() -> None:
    spec, codes = imported({"serialized_space": "{not json"}, key="shop")
    assert spec is None
    assert codes[0].startswith("genie_import_shape")


def test_normalized_paths_are_reported() -> None:
    body = copy.deepcopy(BODY)
    body["instructions"]["text_instructions"][0]["content"] = ["Answer in the shop currency. ", "Round to cents."]
    body["data_sources"]["mcp_connections"][0]["disabled_tools"] = ["delete", "delete"]
    spec, codes = imported(body, key="shop")
    assert spec is not None
    suffix = "renders differently from the deployed agent"
    assert sorted(codes) == [
        f"genie_import_normalized: data_sources.mcp_connections[tickets].disabled_tools {suffix}",
        f"genie_import_normalized: instructions.text_instructions[{uid(2)}].content {suffix}",
    ]


def test_an_import_that_would_not_render_reports_why() -> None:
    body = copy.deepcopy(BODY)
    body["instructions"]["sql_snippets"]["filters"][0]["sql"] = [" "]
    spec, codes = imported(body, key="shop")
    assert spec is None
    assert any(code.startswith("genie_snippet") for code in codes)


def test_differences_name_order_and_missing_items() -> None:
    before = {"a": [{"id": "1"}, {"id": "2"}], "b": 1}
    assert differences(before, {"a": [{"id": "2"}, {"id": "1"}], "b": 1}) == ["a (order)"]
    assert differences(before, {"a": [{"id": "1"}], "b": 2}) == ["a[2]", "b"]


@pytest.mark.parametrize(
    ("title", "key"), [("Shop sales", "shop_sales"), ("2024 KPIs!", "agent_2024_kpis"), ("", "agent")]
)
def test_default_key_from_title(title: str, key: str) -> None:
    assert default_key(title) == key


def test_the_python_source_loads_and_renders_the_same_body() -> None:
    body = copy.deepcopy(BODY)
    body["data_sources"]["volumes"] = [{"identifier": "shop.files.manuals"}]
    spec, _ = imported({**RESPONSE, "serialized_space": json.dumps(body)})
    assert spec is not None
    source = to_python(spec, origin="space abc123")
    assert source == to_python(spec, origin="space abc123")
    assert "SHOP_SALES = GenieSpaceSpec(" in source
    assert "ExtraField" in source
    namespace: dict[str, Any] = {}
    exec(compile(source, "shop_sales.py", "exec"), namespace)  # noqa: S102 - the generated declaration under test
    loaded = namespace["SHOP_SALES"]
    assert loaded == spec
    assert rendered(loaded) == body
    assert isinstance(loaded.extra[0], ExtraField)

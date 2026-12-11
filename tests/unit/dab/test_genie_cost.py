"""Genie cost per agent on synthetic system-table rows: the warehouse cap, the free SKU and the completeness window."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest

from bricksmith.dab import genie_cost as cost
from bricksmith.dab import genie_usage as usage
from bricksmith.tasks.genie_usage import SCHEMAS, usage_options

NOW = datetime(2026, 3, 10, 6, 0, tzinfo=UTC)
TODAY = NOW.date()
DAY = date(2026, 3, 1)
SP = "0f1e2d3c-4b5a-6978-8091-a2b3c4d5e6f7"


def line(day: date, warehouse: str, list_cost: float | None) -> dict[str, Any]:
    return {"usage_date": day, "warehouse_id": warehouse, "list_cost": list_cost}


def query(  # noqa: PLR0913, PLR0917 - one column per argument
    day: date, warehouse: str, space: str | None, identity: str, queries: int, duration: float
) -> dict[str, Any]:
    return {
        "usage_date": day, "warehouse_id": warehouse, "space_id": space, "identity": identity, "queries": queries,
        "duration_ms": duration,
    }  # fmt: skip


def rows_of(**kwargs: Any) -> list[dict[str, Any]]:  # noqa: ANN401 - forwarded keywords
    return cost.agent_cost_rows(today=TODAY, latency_days=2, loaded_at=NOW, **kwargs)


def test_identity_types_come_from_the_run_as_identity() -> None:
    assert cost.identity_type("ana@example.com") == cost.USER
    assert cost.identity_type(SP) == cost.SERVICE_PRINCIPAL
    assert cost.identity_type("svc-reporting") == cost.UNKNOWN
    assert cost.identity_type(None) == ""


def test_the_estimate_shares_the_warehouse_line_by_duration_and_never_exceeds_it() -> None:
    lines = [line(DAY, "w1", 6.0), line(DAY, "w1", 4.0)]
    queries = [
        query(DAY, "w1", "spaceA", "ana@example.com", 3, 3000.0),
        query(DAY, "w1", "spaceB", SP, 1, 1000.0),
        query(DAY, "w1", None, "etl@example.com", 5, 6000.0),
    ]
    rows = rows_of(warehouse=lines, queries=queries)
    by_space = {row["space_id"]: row for row in rows}
    assert set(by_space) == {"spaceA", "spaceB"}
    assert by_space["spaceA"]["list_cost"] == pytest.approx(3.0)
    assert by_space["spaceB"]["list_cost"] == pytest.approx(1.0)
    assert sum(row["list_cost"] for row in rows) <= 10.0
    assert by_space["spaceA"]["identity_type"] == cost.USER
    assert by_space["spaceA"]["identity"] == ""
    assert by_space["spaceB"]["identity_type"] == cost.SERVICE_PRINCIPAL
    assert {row["method"] for row in rows} == {cost.ESTIMATE}
    assert {row["warehouse_list_cost"] for row in rows} == {10.0}
    assert all(set(row) == set(SCHEMAS["agent_cost"]) for row in rows)


def test_identities_are_written_only_when_asked() -> None:
    queries = [query(DAY, "w1", "spaceA", "ana@example.com", 1, 10.0), query(DAY, "w1", "spaceA", "bo@x.org", 1, 10.0)]
    hidden = rows_of(warehouse=[line(DAY, "w1", 2.0)], queries=queries)
    assert [(row["identity"], row["queries"]) for row in hidden] == [("", 2)]
    shown = rows_of(warehouse=[line(DAY, "w1", 2.0)], queries=queries, by_identity=True)
    assert sorted(row["identity"] for row in shown) == ["ana@example.com", "bo@x.org"]
    assert sum(row["list_cost"] for row in shown) == pytest.approx(2.0)


def test_an_unpriced_warehouse_line_leaves_the_estimate_null() -> None:
    rows = rows_of(warehouse=[line(DAY, "w1", None)], queries=[query(DAY, "w1", "spaceA", "a@x.org", 1, 5.0)])
    assert rows[0]["list_cost"] is None
    assert rows[0]["warehouse_list_cost"] is None


def test_attributed_cost_is_capped_at_the_warehouse_line() -> None:
    attributed = [
        {"usage_date": DAY, "warehouse_id": "w1", "space_id": "spaceA", "list_cost": 9.0},
        {"usage_date": DAY, "warehouse_id": "w1", "space_id": "spaceB", "list_cost": 3.0},
        {"usage_date": DAY, "warehouse_id": "w2", "space_id": "spaceA", "list_cost": 1.0},
    ]
    rows = rows_of(warehouse=[line(DAY, "w1", 6.0), line(DAY, "w2", 5.0)], attributed=attributed)
    found = {(row["warehouse_id"], row["space_id"]): row for row in rows}
    assert found["w1", "spaceA"]["list_cost"] == pytest.approx(4.5)
    assert found["w1", "spaceB"]["list_cost"] == pytest.approx(1.5)
    assert found["w1", "spaceA"]["capped"] is True
    assert found["w2", "spaceA"]["list_cost"] == pytest.approx(1.0)
    assert found["w2", "spaceA"]["capped"] is False
    assert {row["method"] for row in rows} == {cost.ATTRIBUTED}
    assert sum(row["list_cost"] for row in rows if row["warehouse_id"] == "w1") <= 6.0


def test_free_model_usage_carries_no_price() -> None:
    usage_rows = [
        {"usage_date": DAY, "surface": "GENIE_AGENTS", "identity": "a@x.org", "sku_name": "FREE_SKU",
         "usage_unit": "DBU", "quantity": 3.0, "list_cost": None},
        {"usage_date": DAY, "surface": "GENIE_AGENTS", "identity": SP, "sku_name": "PAID_SKU",
         "usage_unit": "DBU", "quantity": 2.0, "list_cost": 1.4},
        {"usage_date": DAY, "surface": "GENIE_AGENTS", "identity": "b@x.org", "sku_name": "PROMO_SKU",
         "usage_unit": "DBU", "quantity": 1.0, "list_cost": 0.0},
    ]  # fmt: skip
    rows = cost.model_cost_rows(usage_rows, today=TODAY, latency_days=2, loaded_at=NOW)
    found = {row["sku_name"]: row for row in rows}
    assert found["FREE_SKU"]["free"] is True
    assert found["FREE_SKU"]["list_cost"] is None
    assert found["PROMO_SKU"]["free"] is True
    assert found["PROMO_SKU"]["list_cost"] is None
    assert found["PAID_SKU"]["free"] is False
    assert found["PAID_SKU"]["list_cost"] == pytest.approx(1.4)
    assert found["PAID_SKU"]["identity_type"] == cost.SERVICE_PRINCIPAL
    assert all(set(row) == set(SCHEMAS["model_cost"]) for row in rows)


def test_recent_days_are_marked_incomplete() -> None:
    assert cost.complete(date(2026, 3, 8), TODAY, 2) is True
    assert cost.complete(date(2026, 3, 9), TODAY, 2) is False
    assert cost.complete(TODAY, TODAY, 0) is True
    rows = rows_of(warehouse=[line(TODAY, "w1", 1.0)], queries=[query(TODAY, "w1", "s", "a@x.org", 1, 1.0)])
    assert rows[0]["complete"] is False


def test_the_statements_read_only_the_declared_warehouses_and_genie_products() -> None:
    assert "IN ('w1', 'w-2')" in cost.query_sql(["w1", "w-2"], 7)
    assert "query_source.genie_space_id" in cost.query_sql(["w1"], 7)
    assert "system.billing.attributed_cost" in cost.attributed_sql(["w1"], 7)
    assert "date_sub(current_date(), 7)" in cost.warehouse_sql(["w1"], 7)
    assert "billing_origin_product LIKE 'GENIE%'" in cost.model_sql(30)


def options(kind: str, **values: object) -> dict[str, Any]:
    chosen: dict[str, Any] = usage_options({"usage": kind, **values})
    return chosen


def test_the_collector_routes_the_cost_kinds_to_their_statements() -> None:
    seen: list[str] = []

    def sql(text: str) -> list[dict[str, Any]]:
        seen.append(text)
        if "system.query.history" in text:
            return [query(DAY, "w1", "spaceA", "a@x.org", 1, 1.0)]
        if "attributed_cost" in text:
            return [{"usage_date": DAY, "warehouse_id": "w1", "space_id": "spaceA", "list_cost": 1.0}]
        if "LIKE 'GENIE%'" in text:
            return [{"usage_date": DAY, "surface": "s", "identity": "", "sku_name": "K", "quantity": 1.0}]
        return [line(DAY, "w1", 2.0)]

    sources = usage.UsageSources(sql=sql, now=lambda: NOW)
    estimate = usage.collect(options("agent_cost", usage_warehouses=("w1",)), sources, "m.o.a")
    assert [row["list_cost"] for row in estimate] == [pytest.approx(2.0)]
    assert len(seen) == 2
    seen.clear()
    attributed = usage.collect(
        options("agent_cost", usage_warehouses=("w1",), usage_sql_cost="attributed"), sources, "m.o.a"
    )
    assert [row["method"] for row in attributed] == ["attributed"]
    assert any("attributed_cost" in text for text in seen)
    model = usage.collect(options("model_cost"), sources, "m.o.m")
    assert [(row["sku_name"], row["free"]) for row in model] == [("K", True)]


def test_the_cost_kinds_get_a_sql_source() -> None:
    from types import SimpleNamespace  # noqa: PLC0415

    ctx: Any = SimpleNamespace(execution=SimpleNamespace(bundle_target=""), io=SimpleNamespace(spark=None))
    for kind, values in (("agent_cost", {"usage_warehouses": ("w1",)}), ("model_cost", {})):
        assert usage.default_sources(ctx, options(kind, **values)).sql is not None


def test_the_cost_statements_share_the_priced_usage_join() -> None:
    from bricksmith.billing import tables  # noqa: PLC0415
    from bricksmith.billing.pricing import priced_usage  # noqa: PLC0415

    part = priced_usage()
    for statement in (cost.warehouse_sql(["w1"], 7), cost.model_sql(7), usage.cost_sql(["w1"], 7)):
        assert part.from_clause in statement
        assert part.money in statement
    assert tables.QUERY_HISTORY in cost.query_sql(["w1"], 7)
    assert tables.ATTRIBUTED_COST in cost.attributed_sql(["w1"], 7)


def test_an_unavailable_attributed_table_falls_back_to_the_estimate_with_a_reason() -> None:
    seen: list[str] = []

    def sql(text: str) -> list[dict[str, Any]]:
        seen.append(text)
        if "attributed_cost" in text:
            msg = "[TABLE_OR_VIEW_NOT_FOUND] The table or view `system`.`billing`.`attributed_cost` cannot be found"
            raise RuntimeError(msg)
        if "system.query.history" in text:
            return [query(DAY, "w1", "spaceA", "a@x.org", 1, 1.0)]
        return [line(DAY, "w1", 2.0)]

    notes: list[str] = []
    chosen = options("agent_cost", usage_warehouses=("w1",), usage_sql_cost="attributed")
    rows = cost.agent_cost(chosen, sql, NOW, notes)
    assert {row["method"] for row in rows} == {cost.ESTIMATE}
    assert len(notes) == 1
    assert "system.billing.attributed_cost" in notes[0]
    assert "TABLE_OR_VIEW_NOT_FOUND" in notes[0]
    assert any("system.query.history" in text for text in seen)


def test_an_unknown_probe_answer_keeps_the_attributed_read() -> None:
    def sql(text: str) -> list[dict[str, Any]]:
        if text.startswith("SELECT 1 FROM"):
            msg = "PERMISSION_DENIED: no select"
            raise RuntimeError(msg)
        if "attributed_cost" in text:
            return [{"usage_date": DAY, "warehouse_id": "w1", "space_id": "spaceA", "list_cost": 1.0}]
        return [line(DAY, "w1", 2.0)]

    notes: list[str] = []
    chosen = options("agent_cost", usage_warehouses=("w1",), usage_sql_cost="attributed")
    rows = cost.agent_cost(chosen, sql, NOW, notes)
    assert {row["method"] for row in rows} == {cost.ATTRIBUTED}
    assert notes == []

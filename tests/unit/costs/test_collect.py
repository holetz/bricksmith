from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from bricksmith.costs import collect

NOW = datetime(2026, 1, 3, tzinfo=UTC)
RESOURCES = {"jobs": {"11": "nightly"}, "warehouses": {}}


def test_the_usage_statement_prices_groups_and_filters_the_window() -> None:
    text = collect.usage_sql(35, ("project",))
    assert "system.billing.usage" in text
    assert "system.billing.list_prices" in text
    assert "date_sub(current_date(), 35)" in text
    assert "u.custom_tags['project'] AS tag_0" in text
    assert text.count("u.custom_tags['project']") == 2  # selected and grouped


def test_a_tag_key_that_is_not_a_plain_name_is_refused() -> None:
    with pytest.raises(ValueError, match="plain name"):
        collect.usage_sql(7, ("a'; DROP",))


def test_the_wasted_statement_reads_failed_runs_only() -> None:
    text = collect.wasted_sql(10)
    assert "system.lakeflow.job_run_timeline" in text
    assert "'FAILED', 'ERROR', 'TIMED_OUT'" in text


def test_usage_rows_carry_attribution_priced_and_a_null_effective_cost() -> None:
    raw = [
        {"usage_date": "2026-01-02", "workspace_id": "w", "job_id": "11", "sku_name": "JOBS", "quantity": 2,
         "list_cost": "1.5", "unpriced": 0, "currency": "USD", "tag_0": None},
        {"usage_date": date(2026, 1, 2), "warehouse_id": "wh9", "quantity": 1, "list_cost": None, "unpriced": 1,
         "tag_0": "p1"},
        {"usage_date": date(2026, 1, 2), "quantity": 1, "list_cost": 0.5, "unpriced": 0, "tag_0": None},
    ]  # fmt: skip
    rows = collect.usage_rows(raw, resources=RESOURCES, tag_keys=("project",), collected_at=NOW)
    first, second, third = rows
    assert (first["usage_date"], first["resource_kind"], first["resource_id"]) == (date(2026, 1, 2), "job", "11")
    assert (first["attribution"], first["list_cost"], first["priced"], first["effective_cost"]) == (
        "job:nightly",
        1.5,
        True,
        None,
    )
    assert (second["resource_kind"], second["attribution"], second["priced"]) == ("warehouse", "tag:project=p1", False)
    assert (third["resource_kind"], third["resource_id"], third["attribution"]) == ("none", "", "unattributed")
    assert first["collected_at"] == NOW
    assert (first["unpriced_quantity"], second["unpriced_quantity"]) == (0.0, 1.0)


def test_wasted_rows_and_the_kind_dispatch() -> None:
    seen: list[str] = []

    def sql(text: str) -> list[dict]:
        seen.append(text)
        return [{"usage_date": "2026-01-01", "job_id": "11", "run_id": "r", "result_state": "FAILED", "dbus": 3,
                 "list_cost": 2, "currency": "USD"}]  # fmt: skip

    rows = collect.collect("wasted", sql, days=5, resources={}, tag_keys=(), collected_at=NOW)
    assert rows[0]["usage_date"] == date(2026, 1, 1)
    assert (rows[0]["dbus"], rows[0]["list_cost"], rows[0]["result_state"]) == (3.0, 2.0, "FAILED")
    assert collect.collect("usage_daily", lambda _t: [], days=5, resources={}, tag_keys=(), collected_at=NOW) == []
    assert "job_run_timeline" in seen[0]

"""The priced-usage fragment: the four join conditions, the cast and the optional price bound."""

from __future__ import annotations

import pytest

from bricksmith.billing import tables
from bricksmith.billing.pricing import priced_usage


def test_the_join_matches_sku_cloud_unit_and_the_price_interval() -> None:
    clause = priced_usage().from_clause
    assert f"FROM {tables.USAGE} AS u LEFT JOIN {tables.LIST_PRICES} AS p" in clause
    for condition in (
        "u.sku_name = p.sku_name",
        "u.cloud = p.cloud",
        "u.usage_unit = p.usage_unit",
        "u.usage_start_time >= p.price_start_time",
        "(p.price_end_time IS NULL OR u.usage_start_time < p.price_end_time)",
    ):
        assert condition in clause
    assert ":since" not in clause


def test_the_money_casts_the_price_and_the_unpriced_quantity_stays_visible() -> None:
    part = priced_usage()
    assert part.money == "SUM(u.usage_quantity * CAST(p.pricing.default AS DOUBLE))"
    assert part.unpriced == "SUM(CASE WHEN p.pricing.default IS NULL THEN u.usage_quantity ELSE 0 END)"


def test_the_aliases_and_the_since_parameter_are_applied() -> None:
    part = priced_usage("usage", "price", since_param="since")
    assert "AS usage LEFT JOIN" in part.from_clause
    assert "price.price_end_time > CAST(:since AS TIMESTAMP)" in part.from_clause
    assert part.money.startswith("SUM(usage.usage_quantity * CAST(price.pricing.default")


@pytest.mark.parametrize("bad", ["u; DROP", "1u", "a b", ""])
def test_an_alias_that_is_not_a_plain_name_is_refused(bad: str) -> None:
    with pytest.raises(ValueError, match="plain name"):
        priced_usage(usage_alias=bad)
    with pytest.raises(ValueError, match="plain name"):
        priced_usage(since_param=bad)

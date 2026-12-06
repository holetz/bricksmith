"""The exemption debt report: what counts as an exemption, its age and expiry, per rule."""

from __future__ import annotations

import datetime as dt
import tomllib

import pytest

from bricksmith.registry import RegistryFormatError, parse_preset, parse_registry
from bricksmith.registry.debt import collect_debt, per_rule, rule_of

TODAY = dt.date(2027, 1, 10)
PRESET = """
version = 1
[[exceptions]]
finding = "naming.case:column:*"
reason = "Legacy names."
expires = "2027-03-01"
since = "2026-12-01"
[[exceptions]]
finding = "naming.case:table:orders"
reason = "Renamed next quarter."
expires = "2027-01-01"
[[exceptions]]
finding = "registry.grain_missing:*"
reason = "Pending design."
expires = "2027-06-30"
since = "2026-10-01"
"""
REGISTRY = """
version = 1
[[overrides]]
table = "main.sales.orders"
column = "amount"
type = "double"
reason = "Upstream feed."
author = "data-team"
expires = "2027-02-01"
since = "2026-11-01"
"""


def _entries() -> tuple:
    registry = parse_registry(tomllib.loads(REGISTRY))
    preset = parse_preset(tomllib.loads(PRESET))
    return collect_debt(registry, preset, ["naming.case:column:Total", "registry.type_missing:x.y"], TODAY)


def test_rule_is_the_text_before_the_first_colon() -> None:
    assert rule_of("naming.case:column:*") == "naming.case"
    assert rule_of("*") == "*"


def test_every_kind_of_exemption_is_collected_in_a_stable_order() -> None:
    entries = _entries()
    assert [(e.kind, e.rule) for e in entries] == [
        ("exception", "naming.case"),
        ("baseline", "naming.case"),
        ("exception", "naming.case"),
        ("override", "override"),
        ("exception", "registry.grain_missing"),
        ("baseline", "registry.type_missing"),
    ]
    assert entries == _entries()


def test_age_and_days_left_follow_since_and_expires() -> None:
    column = next(e for e in _entries() if e.subject == "naming.case:column:*")
    assert (column.age_days, column.days_left, column.expired) == (40, 50, False)


def test_missing_since_leaves_age_unknown_and_baseline_has_no_expiry() -> None:
    entries = {e.subject: e for e in _entries()}
    assert entries["naming.case:table:orders"].age_days is None
    assert entries["naming.case:column:Total"].days_left is None
    assert not entries["naming.case:column:Total"].expired


def test_an_exemption_past_its_expiry_is_expired() -> None:
    table = next(e for e in _entries() if e.subject == "naming.case:table:orders")
    assert (table.days_left, table.expired) == (-9, True)


def test_per_rule_rows_count_age_and_nearest_expiry() -> None:
    rows = {r.rule: r for r in per_rule(_entries())}
    case = rows["naming.case"]
    assert (case.count, case.oldest_age_days, case.nearest_expiry, case.expired) == (3, 40, "2027-01-01", 1)
    assert rows["override"].oldest_age_days == 70
    assert rows["registry.type_missing"].nearest_expiry is None
    assert list(rows) == sorted(rows)


def test_since_must_be_an_iso_date() -> None:
    bad = PRESET.replace('since = "2026-12-01"', 'since = "last week"')
    with pytest.raises(RegistryFormatError, match="since"):
        parse_preset(tomllib.loads(bad))
    with pytest.raises(RegistryFormatError, match="since"):
        parse_registry(tomllib.loads(REGISTRY.replace('since = "2026-11-01"', 'since = "soon"')))

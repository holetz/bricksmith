"""Records: ids, the stage and runtime derivations and the excerpt rule."""

from __future__ import annotations

import pytest

from bricksmith.platformkb.model import EXCERPT_LIMIT, Record, derive_runtime, derive_stage, make_excerpt, record_id


@pytest.mark.parametrize(
    ("title", "categories", "stage"),
    [
        ("Row filters are generally available", ["Product"], "ga"),
        ("Attributed cost table is now generally available", [], "ga"),
        ("Attributed cost table (Beta)", ["System tables & audit logs"], "beta"),
        ("Genie Agents (Public Preview)", ["Genie"], "public-preview"),
        ("Lakebase (Private Preview)", [], "private-preview"),
        ("Serverless 5 is coming", ["whatscoming", "Product"], "coming"),
        ("Beta (Public Preview)", ["WhatsComing"], "coming"),
        ("A new dashboard layout", ["Product"], "unspecified"),
    ],
)
def test_stage_follows_the_title_and_categories(title: str, categories: list[str], stage: str) -> None:
    assert derive_stage(title, categories) == stage


def test_runtime_is_read_only_from_a_runtime_entry() -> None:
    assert derive_runtime("Databricks Runtime 19.0 is generally available", ["Databricks Runtime"]) == "19.0"
    assert derive_runtime("Databricks Runtime 16.4 LTS (Beta)", ["Databricks Runtime"]) == "16.4 LTS"
    assert derive_runtime("Databricks Runtime 19.0 is generally available", ["Product"]) is None
    assert derive_runtime("Maintenance updates", ["Databricks Runtime"]) is None


def test_record_id_is_stable_and_scoped_to_the_source() -> None:
    assert record_id("docs", "guid-1") == record_id("docs", "guid-1")
    assert record_id("docs", "guid-1") != record_id("sdk", "guid-1")
    assert len(record_id("docs", "guid-1")) == 16


def test_excerpt_drops_markup_and_is_capped() -> None:
    assert make_excerpt("<p>One   <b>two</b>\n three</p>") == "One two three"
    long = make_excerpt("word " * 200)
    assert len(long) == EXCERPT_LIMIT
    assert long.endswith("…")


def test_record_round_trips_through_its_dict() -> None:
    record = Record("a" * 16, "docs", "T", "https://x/y", "2026-01-02", ("A", "B"), "ga", "19.0", "e", "2026-01-03")
    assert Record.from_dict(record.to_dict()) == record
    assert list(record.to_dict()) == sorted(record.to_dict())

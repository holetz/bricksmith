"""The opt-in ``prefixed`` naming preset: loads by name, flags bad synthetic names, leaves defaults alone."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from bricksmith.registry import Registry, RegistryFormatError, parse_registry
from bricksmith.registry.checks import CheckReport, run_check
from bricksmith.registry.preset import builtin_presets, default_preset, load_preset

TODAY = dt.date(2026, 1, 1)


def _registry(table: str, columns: list[str]) -> Registry:
    data: dict[str, object] = {
        "version": 1,
        "columns": [{"name": c, "type": "string", "description": f"The {c} value."} for c in columns],
        "tables": {table: {"description": "Synthetic.", "grain": [columns[0]], "columns": {c: {} for c in columns}}},
    }
    return parse_registry(data)


def _rules(report: CheckReport) -> set[str]:
    return {f.rule for f in report.findings}


def test_builtin_is_listed_and_loads() -> None:
    assert "prefixed" in builtin_presets()
    preset = load_preset("builtin:prefixed")
    assert "dim_" in preset.scopes["table"].prefixes
    assert "key_" in preset.scopes["column"].prefixes


def test_unknown_builtin_fails_clearly() -> None:
    with pytest.raises(RegistryFormatError, match="unknown builtin preset"):
        load_preset("builtin:../secrets")


def test_good_names_pass() -> None:
    registry = _registry("main.sales.fact_orders", ["key_order", "date_placed", "amt_total", "is_paid"])
    assert run_check(registry, load_preset("builtin:prefixed"), today=TODAY).ok


def test_bad_names_are_flagged() -> None:
    registry = _registry("main.sales.orders", ["order_id", "total"])
    report = run_check(registry, load_preset("builtin:prefixed"), today=TODAY)
    assert not report.ok
    assert "naming.prefix" in _rules(report)
    subjects = {f.id for f in report.findings}
    assert "naming.prefix:table:orders" in subjects
    assert "naming.prefix:column:order_id" in subjects


def test_default_preset_does_not_enforce_prefixes() -> None:
    registry = _registry("main.sales.orders", ["order_id", "total"])
    assert "naming.prefix" not in _rules(run_check(registry, default_preset(), today=TODAY))


def test_preset_prefixes_are_documented() -> None:
    root = Path(__file__).resolve().parents[3]
    pages = "".join(p.read_text(encoding="utf-8") for p in (root / "docs/standards/naming").glob("*.md"))
    preset = load_preset("builtin:prefixed")
    for prefix in (*preset.scopes["column"].prefixes, *preset.scopes["table"].prefixes):
        assert f"`{prefix}`" in pages, prefix

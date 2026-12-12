"""Registry column checks: grammar, SQL rendering and load-time validation; synthetic data only."""

from __future__ import annotations

import pytest

from bricksmith.registry import RegistryFormatError, parse_registry
from bricksmith.registry.constraints import ConstraintSyntaxError, render_check, table_constraints


@pytest.mark.parametrize(
    ("entry", "sql"),
    [
        ("in('a', 'b')", "`c` IN ('a', 'b')"),
        ("IN( 'it''s' , 3 )", "`c` IN ('it\\'s', 3)"),
        ("between(0, 100)", "`c` BETWEEN 0 AND 100"),
        ("between(-1.5, 2)", "`c` BETWEEN -1.5 AND 2"),
        ("between('2024-01-01', '2024-12-31')", "`c` BETWEEN '2024-01-01' AND '2024-12-31'"),
        ("matches('^[A-Z]{2}$')", "`c` RLIKE '^(?:^[A-Z]{2}$)\\\\z'"),
        ("matches('[A-Z]{2}')", "`c` RLIKE '^(?:[A-Z]{2})\\\\z'"),
        ("matches('a|b')", "`c` RLIKE '^(?:a|b)\\\\z'"),
    ],
)
def test_entries_render_to_sql(entry: str, sql: str) -> None:
    assert render_check("c", entry) == sql


@pytest.mark.parametrize(
    "entry",
    ["", "x > 1", "in()", "in(a)", "between(1)", "between(1, 2, 3)", "matches(5)", "matches('(')", "matches('a', 'b')"],
)
def test_malformed_entries_are_rejected(entry: str) -> None:
    with pytest.raises(ConstraintSyntaxError):
        render_check("c", entry)


def _registry(checks: list[str], *, not_null: bool = False) -> object:
    return parse_registry(
        {
            "version": 1,
            "columns": [{"name": "code", "type": "string", "checks": checks, "not_null": not_null}],
            "tables": {"m.s.t": {"columns": {"code": {}, "other": {"type": "int"}}}},
        }
    )


def test_registry_load_rejects_a_malformed_check() -> None:
    with pytest.raises(RegistryFormatError, match="must be in"):
        _registry(["code > 1"])


def test_table_constraints_cover_present_columns_only() -> None:
    registry = _registry(["in('A', 'B')"], not_null=True)
    found = table_constraints(registry, "m.s.t", ["code", "other"])  # type: ignore[arg-type]
    assert [c.expr for c in found] == ["`code` IS NOT NULL", "`code` IN ('A', 'B')"]
    assert table_constraints(registry, "m.s.t", ["other"]) == ()  # type: ignore[arg-type]
    assert table_constraints(registry, "m.s.missing", ["code"]) == ()  # type: ignore[arg-type]

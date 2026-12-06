"""Column overrides declared in the registry: parsing, validity, and the findings they produce."""

from __future__ import annotations

import tomllib

import pytest

from bricksmith.registry import OverrideSpec, Registry, RegistryFormatError, parse_registry

BASE = """
version = 1
[[columns]]
name = "amount"
type = "decimal(18,2)"
description = "Amount."
[tables."main.sales.orders"]
grain = ["amount"]
[tables."main.sales.orders".columns.amount]
"""
DECLARATION = """
[[overrides]]
table = "main.sales.orders"
column = "amount"
type = "double"
reason = "Upstream feed delivers doubles."
author = "data-team"
expires = "2027-03-31"
"""


def _parse(text: str) -> Registry:
    return parse_registry(tomllib.loads(text))


def test_declaration_is_parsed_with_reason_author_and_expiry() -> None:
    registry = _parse(BASE + DECLARATION)
    assert registry.overrides == (
        OverrideSpec(
            "main.sales.orders", "amount", "double", "Upstream feed delivers doubles.", "data-team", "2027-03-31"
        ),
    )


def test_registry_without_overrides_has_none() -> None:
    assert _parse(BASE).overrides == ()


@pytest.mark.parametrize("missing", ["table", "column", "type", "reason", "author", "expires"])
def test_every_field_is_required(missing: str) -> None:
    text = "\n".join(line for line in DECLARATION.splitlines() if not line.startswith(f"{missing} ="))
    with pytest.raises(RegistryFormatError, match=missing):
        _parse(BASE + text)


def test_blank_reason_is_refused() -> None:
    with pytest.raises(RegistryFormatError, match="reason"):
        _parse(BASE + DECLARATION.replace("Upstream feed delivers doubles.", "  "))


def test_invalid_date_and_unknown_key_are_refused() -> None:
    with pytest.raises(RegistryFormatError, match="invalid date"):
        _parse(BASE + DECLARATION.replace("2027-03-31", "soon"))
    with pytest.raises(RegistryFormatError, match="unknown keys"):
        _parse(BASE + DECLARATION + 'owner = "x"\n')

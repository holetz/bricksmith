"""Column overrides declared in the registry: parsing, validity, and the findings they produce."""

from __future__ import annotations

import datetime as dt
import textwrap
import tomllib
from typing import TYPE_CHECKING

import pytest

from bricksmith.graph import load_graph
from bricksmith.registry import (
    OverrideSpec,
    Registry,
    RegistryFormatError,
    default_preset,
    parse_registry,
    run_check,
)

if TYPE_CHECKING:
    from pathlib import Path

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


# --- findings -------------------------------------------------------------------------------------------------

REGISTRY = """
version = 1
[[columns]]
name = "order_id"
type = "bigint"
description = "Order key."
[tables."main.sales.orders"]
grain = ["order_id"]
[tables."main.sales.orders".columns.order_id]
[tables."main.sales.items"]
grain = ["order_id"]
[tables."main.sales.items".columns.order_id]
"""
TASK = """
    from bricksmith.tasks import OverwriteTable

    class {name}(OverwriteTable):
        schema = {{"order_id": "{type}"}}

        def build(self, ctx):
            return None
"""
ORDERS_STRING = TASK.format(name="Orders", type="string")
ITEMS_STRING = TASK.format(name="Items", type="string")
ORDERS_OK = TASK.format(name="Orders", type="bigint")


def _override(table: str = "main.sales.orders", expires: str = "2027-03-31", type_: str = "string") -> str:
    return (
        f'\n[[overrides]]\ntable = "{table}"\ncolumn = "order_id"\ntype = "{type_}"\n'
        f'reason = "Feed sends text keys."\nauthor = "data-team"\nexpires = "{expires}"\n'
    )


def _rules(tmp_path: Path, registry: str, tasks: dict[str, str], *, graph: bool = True) -> dict[str, str]:
    (tmp_path / "bricksmith.toml").write_text("", encoding="utf-8")
    for name, text in tasks.items():
        path = tmp_path / "catalogs/main/sales" / f"{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    parsed = _parse(registry)
    report = run_check(
        parsed, default_preset(), today=dt.date(2027, 1, 1), graph=load_graph(tmp_path) if graph else None
    )
    return {f.id: f.rule for f in report.findings if f.status == "active"}


def test_an_undeclared_override_fails_as_a_human_decision(tmp_path: Path) -> None:
    ids = _rules(tmp_path, REGISTRY, {"orders": ORDERS_STRING})
    assert "registry.type_mismatch:main.sales.orders.order_id" in ids


def test_the_same_override_in_two_tables_is_classified_for_promotion(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text("", encoding="utf-8")
    for name, text in {"orders": ORDERS_STRING, "items": ITEMS_STRING}.items():
        path = tmp_path / "catalogs/main/sales" / f"{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    report = run_check(_parse(REGISTRY), default_preset(), graph=load_graph(tmp_path))
    messages = {f.id: f.message for f in report.findings if f.rule == "registry.type_mismatch"}
    assert len(messages) == 2
    assert all("promote:" in m for m in messages.values())


def test_a_single_undeclared_override_says_human_decision(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text("", encoding="utf-8")
    path = tmp_path / "catalogs/main/sales/orders.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(ORDERS_STRING), encoding="utf-8")
    report = run_check(_parse(REGISTRY), default_preset(), graph=load_graph(tmp_path))
    assert "human decision:" in next(f.message for f in report.findings if f.rule == "registry.type_mismatch")


def test_a_declared_unexpired_override_passes(tmp_path: Path) -> None:
    assert _rules(tmp_path, REGISTRY + _override(), {"orders": ORDERS_STRING}) == {}


def test_an_expired_override_fails_even_when_code_uses_it(tmp_path: Path) -> None:
    ids = _rules(tmp_path, REGISTRY + _override(expires="2026-12-31"), {"orders": ORDERS_STRING})
    assert ids == {"override.expired:main.sales.orders.order_id": "override.expired"}


def test_an_expired_override_fails_without_a_graph(tmp_path: Path) -> None:
    ids = _rules(tmp_path, REGISTRY + _override(expires="2026-12-31"), {}, graph=False)
    assert list(ids.values()) == ["override.expired"]


def test_the_last_day_of_a_declaration_is_still_valid(tmp_path: Path) -> None:
    assert _rules(tmp_path, REGISTRY + _override(expires="2027-01-01"), {"orders": ORDERS_STRING}) == {}


def test_a_declaration_for_another_type_does_not_cover_the_code(tmp_path: Path) -> None:
    ids = _rules(tmp_path, REGISTRY + _override(type_="int"), {"orders": ORDERS_STRING})
    assert "registry.type_mismatch:main.sales.orders.order_id" in ids


def test_an_unused_declaration_is_a_removal_warning(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text("", encoding="utf-8")
    path = tmp_path / "catalogs/main/sales/orders.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(ORDERS_OK), encoding="utf-8")
    report = run_check(_parse(REGISTRY + _override()), default_preset(), graph=load_graph(tmp_path))
    unused = [f for f in report.findings if f.rule == "override.unused"]
    assert [(f.severity, "remove" in f.message) for f in unused] == [("warning", True)]
    assert report.ok


def test_a_declaration_equal_to_the_registry_type_is_class_remove() -> None:
    report = run_check(_parse(REGISTRY + _override(type_="bigint")), default_preset(), today=dt.date(2027, 1, 1))
    assert [f.rule for f in report.findings] == ["override.unused"]


def test_declarations_pointing_at_nothing_fail() -> None:
    text = REGISTRY + _override(table="main.sales.ghost") + _override().replace('"order_id"', '"nope"')
    report = run_check(_parse(text), default_preset(), today=dt.date(2027, 1, 1))
    assert {f.rule for f in report.findings} == {"override.table_unknown", "override.column_unknown"}
    assert not report.ok

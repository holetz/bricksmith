"""The context budget: the shipped pack and tool catalog fit, and each kind of overrun fails with its own code."""

from __future__ import annotations

from bricksmith.agentpack import check_budgets, measure_pack, shipped_catalog, shipped_pack
from bricksmith.agentpack.budget import (
    CATALOG_CHARS,
    FLOW_CHARS,
    PACK_CHARS,
    ROUTER_CHARS,
    SKILL_CHARS,
    TOOL_CHARS,
    Budgets,
)


def test_the_shipped_pack_and_tool_catalog_are_within_budget() -> None:
    assert check_budgets() == []


def test_the_measures_cover_the_real_files_and_tools() -> None:
    pack = measure_pack(shipped_pack())
    assert len(pack) == 21
    assert all(size > 0 for size in pack.values())
    assert len(shipped_catalog()) >= 10


def _codes(pack: dict[str, int], catalog: dict[str, int]) -> list[tuple[str, str]]:
    return [(f.code, f.path) for f in check_budgets(pack, catalog)]


def test_an_oversized_flow_fails() -> None:
    assert _codes({"s/SKILL.md": 10, "s/flows/a.md": FLOW_CHARS + 1}, {}) == [("BG001", "s/flows/a.md")]


def test_an_oversized_router_fails() -> None:
    assert _codes({"s/SKILL.md": ROUTER_CHARS + 1}, {}) == [("BG002", "s/SKILL.md")]


def test_an_oversized_skill_fails_though_each_file_fits() -> None:
    each = SKILL_CHARS // 3 + 1
    pack = {"s/SKILL.md": ROUTER_CHARS - 1, "s/flows/a.md": each, "s/flows/b.md": each, "s/flows/c.md": each}
    assert _codes(pack, {}) == [("BG003", "s")]


def test_an_oversized_pack_fails_though_each_skill_fits() -> None:
    pack = {f"s{n}/SKILL.md": ROUTER_CHARS for n in range(PACK_CHARS // ROUTER_CHARS + 1)}
    assert _codes(pack, {}) == [("BG004", ".")]


def test_an_oversized_tool_and_catalog_fail() -> None:
    assert _codes({}, {"big": TOOL_CHARS + 1}) == [("BG005", "big")]
    many = {f"t{n}": TOOL_CHARS for n in range(CATALOG_CHARS // TOOL_CHARS + 1)}
    assert _codes({}, many) == [("BG006", ".")]


def test_a_failure_names_the_item_its_size_and_the_budget() -> None:
    (finding,) = check_budgets({"s/SKILL.md": 5}, {"big": 9}, Budgets(tool=8))
    assert (finding.code, finding.path) == ("BG005", "big")
    assert "9" in finding.message
    assert "8" in finding.message

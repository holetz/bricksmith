"""The context budget: the fixed size of the agent pack and of the MCP tool catalog, checked against declared limits.

Every skill description, flow and tool schema a harness loads costs context before the agent does anything, and that
cost grows unnoticed one addition at a time. The budgets below are declared constants; ``check_budgets`` measures the
shipped pack and the tool catalog and returns a finding for each item over its limit. Size is counted in characters
(a token is about four), which is deterministic and needs no tokenizer; runtime token accounting is not measured here.
Codes: ``BG001`` a flow, ``BG002`` a router, ``BG003`` a skill (router plus flows), ``BG004`` the whole pack,
``BG005`` one tool, ``BG006`` the whole tool catalog. Raise a budget only by editing its constant in a reviewed change.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bricksmith.agentpack.lint import FLOWS_DIR, ROUTER_FILE, Finding, shipped_pack

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from bricksmith.mcp.tools import Tool

FLOW_CHARS = 900
ROUTER_CHARS = 750
SKILL_CHARS = 2_600
PACK_CHARS = 9_500
TOOL_CHARS = 1_100
CATALOG_CHARS = 9_500


@dataclass(frozen=True)
class Budgets:
    """The declared limits, in characters; each defaults to its module constant."""

    flow: int = FLOW_CHARS
    router: int = ROUTER_CHARS
    skill: int = SKILL_CHARS
    pack: int = PACK_CHARS
    tool: int = TOOL_CHARS
    catalog: int = CATALOG_CHARS


def measure_pack(root: Path) -> dict[str, int]:
    """Return the size in characters of each router (``<skill>/SKILL.md``) and flow (``<skill>/flows/<f>.md``)."""
    sizes: dict[str, int] = {}
    for router in sorted(root.glob(f"*/{ROUTER_FILE}")):
        for path in (router, *sorted((router.parent / FLOWS_DIR).glob("*.md"))):
            sizes[path.relative_to(root).as_posix()] = len(path.read_text(encoding="utf-8"))
    return sizes


def measure_catalog(tools: Iterable[Tool]) -> dict[str, int]:
    """Return the size in characters of each tool's ``tools/list`` entry, as the compact JSON a harness loads."""
    return {tool.name: len(json.dumps(tool.describe(), separators=(",", ":"))) for tool in tools}


def shipped_catalog() -> dict[str, int]:
    """Return the catalog sizes of every tool the MCP server exposes; nothing connects to a workspace."""
    from bricksmith.mcp.server import build_parser, build_tools  # noqa: PLC0415 - the server imports every tool set

    return measure_catalog(build_tools(build_parser().parse_args([])))


def check_budgets(
    pack: dict[str, int] | None = None, catalog: dict[str, int] | None = None, budgets: Budgets = Budgets()
) -> list[Finding]:
    """Return a finding for each measured item over its budget; the shipped pack and catalog by default."""
    if pack is None:
        pack = measure_pack(shipped_pack())
    if catalog is None:
        catalog = shipped_catalog()
    findings: list[Finding] = []
    per_skill: dict[str, int] = {}
    for path, size in pack.items():
        is_router = path.endswith(f"/{ROUTER_FILE}")
        limit, code, kind = (budgets.router, "BG002", "router") if is_router else (budgets.flow, "BG001", "flow")
        if size > limit:
            findings.append(Finding(code, path, 0, f"{kind} is {size} characters; the budget is {limit}"))
        skill_name = path.split("/", 1)[0]
        per_skill[skill_name] = per_skill.get(skill_name, 0) + size
    findings.extend(
        Finding("BG003", name, 0, f"skill is {size} characters; the budget is {budgets.skill}")
        for name, size in per_skill.items()
        if size > budgets.skill
    )
    if (total := sum(pack.values())) > budgets.pack:
        findings.append(Finding("BG004", ".", 0, f"pack is {total} characters; the budget is {budgets.pack}"))
    findings.extend(
        Finding("BG005", name, 0, f"tool entry is {size} characters; the budget is {budgets.tool}")
        for name, size in catalog.items()
        if size > budgets.tool
    )
    if (total := sum(catalog.values())) > budgets.catalog:
        findings.append(
            Finding("BG006", ".", 0, f"tool catalog is {total} characters; the budget is {budgets.catalog}")
        )
    return findings

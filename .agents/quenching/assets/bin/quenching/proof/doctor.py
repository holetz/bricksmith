"""Assemble the proof inventory and static findings."""
from __future__ import annotations

import json
from collections import Counter

from quenching.common.front import doctor as front_doctor, inspect as front_inspect
from quenching.proof.checks import CHECK_REGISTRY, conditional_status
from quenching.proof.inventory import build_inventory


def inspect_proof(root: str) -> tuple[dict | None, dict]:
    """Return one inventory envelope with all findings, or a refusal payload."""
    return front_inspect(root, build_inventory, CHECK_REGISTRY,
                         enrich=lambda inventory: {
                             "scanned": len(inventory.test_modules),
                             "suiteRun": False,
                             "conditional": conditional_status(inventory),
                         })


def doctor(root: str) -> tuple[dict | None, dict, int]:
    """Run static proof checks; exit 1 means findings and 2 means refusal."""
    return front_doctor(root, build_inventory, CHECK_REGISTRY,
                        enrich=lambda inventory: {
                            "scanned": len(inventory.test_modules),
                            "suiteRun": False,
                            "conditional": conditional_status(inventory),
                        })


# Compact characters one JSON report may take, under the MCP server's 60,000-character cut.
REPORT_BUDGET = 50_000
NOTE_RESERVE = 1_000   # room for `omitted` and `hint`
# The envelope's lists, in the order the budget is spent on them: the ones that grow with the suite
# come last, so they never push the CI out.
DETAILS = ("findings", "layers", "ci", "measuredRoots", "exclusions", "sourceSurfaces",
           "fixtures", "conftests", "testModules")
HEAD = ("ok", "errors", "warnings")


def _head(payload: dict) -> dict:
    return {key: payload[key] for key in HEAD if key in payload}


def _size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _fitting(items: list, room: int) -> list:
    """The longest prefix of `items` that takes at most `room` characters."""
    for count, item in enumerate(items):
        room -= _size(item) + 1
        if room < 0:
            return items[:count]
    return items


def _hint(omitted: dict[str, int], read: dict[str, int]) -> str:
    calls = "; ".join(f"`--detail {name} --offset {read[name]}`" for name in omitted)
    return f"left out, counted in `omitted`; read on with {calls} (MCP: `detail`, `offset`)"


def report(payload: dict) -> dict:
    """The JSON of the doctor and of the inventory (which has no verdict and no findings): verdict
    and findings first, every list cut to the budget.

    `testModules` becomes `testModulesByLayer`; whatever a list lost is counted in `omitted`, and
    `hint` names the call that reads it."""
    by_layer = Counter(item["layer"] or "(none)" for item in payload["testModules"])
    rest = {key: value for key, value in payload.items()
            if key not in DETAILS and key not in (*HEAD, "gate")}
    rest["testModulesByLayer"] = dict(sorted(by_layer.items()))
    head = _head(payload)
    room = REPORT_BUDGET - NOTE_RESERVE - _size({**head, "gate": payload["gate"], **rest})
    lists, omitted = {}, {}
    for name in (name for name in DETAILS if name in payload):
        kept = [] if name == "testModules" else _fitting(payload[name], room)
        if name != "testModules":
            lists[name] = kept
            room -= _size({name: kept})
        if len(kept) < len(payload[name]):
            omitted[name] = len(payload[name]) - len(kept)
    note = {"omitted": omitted}
    if omitted:
        note["hint"] = _hint(omitted, {name: len(lists.get(name, ())) for name in omitted})
    return {**head, **note, "gate": payload["gate"], **lists, **rest}


def detail_page(payload: dict, name: str, offset: int) -> dict:
    """One list of the envelope from `offset` on, in the same budget and at least one item long."""
    items = payload[name][offset:]
    kept = _fitting(items, REPORT_BUDGET - NOTE_RESERVE) or items[:1]
    left = len(items) - len(kept)
    note = {"omitted": {name: left} if left else {}}
    if left:
        note["hint"] = _hint(note["omitted"], {name: offset + len(kept)})
    return {**_head(payload), **note, "offset": offset, name: kept}

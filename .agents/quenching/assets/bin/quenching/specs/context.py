"""The chat context (spec 757): one compact, bounded snapshot of the project an AI chat talks
about, in `management/v1` shape (kind `chatContext`).

This module is the pure half — the budget, the cut with its markers, the activity summary and
the tool contract a chat may call. `commands/context.py` gathers the blocks from the same
derivations the dedicated verbs use (`rank`, `forecast --dues`, `flow`, `activity`,
`roles`) and hands them here. Stdlib only; nothing here reads the store.

The budget is in tokens, measured as `ceil(chars / CHARS_PER_TOKEN)` of the compact JSON. Fixed
caps per list come first (`CAPS`); past the budget, lists lose items from their tail in
`CUT_ORDER` until the payload fits, each cut recorded in `budget.truncated` as
`{section, kept, dropped}`. Every list sits beside a `count` (its total before any cut), so a cut
shows even to a reader that skips `budget`."""
from __future__ import annotations

import json

CHARS_PER_TOKEN = 4
DEFAULT_BUDGET, MIN_BUDGET, MAX_BUDGET = 2000, 500, 20000
CAPS = {"demand": 10, "dues": 5, "aging": 5, "overAge": 5, "recent": 5}
# The lists the cut shortens, least needed first: a path into the payload, then a label.
CUT_ORDER = (("activity", "recent"), ("demand", "items"), ("risks", "aging", "items"),
             ("risks", "overAge", "items"), ("risks", "dues", "items"), ("teams", "items"))
CONFIRM = "propose-then-confirm"
# What a chat may call through the grouped MCP tools: reads at will, writes only after the human
# confirmed the proposal. Every write goes through the role guard of `cli.main`.
CHAT_TOOLS = {
    "read": ["context", "status", "list", "rank", "waiting", "flow", "forecast", "activity",
             "milestones", "okrs", "projects", "steps", "notes", "areas", "people", "teams", "whoami", "roles",
             "epic_progress", "section"],
    "write": ["create", "record", "team", "area", "owner", "assignees",
              "milestone", "milestone_order", "okr_link", "project_set", "step_set", "service", "due", "effort",
              "discover", "note", "note_read", "place"],
    "confirm": CONFIRM,
}
DEMAND_KEYS = ("rank", "tier", "id", "title", "stage", "classOfService", "due", "wsjf", "team",
               "reason")
DUE_KEYS = ("id", "title", "due", "p85", "probabilityByDue", "risk")
AGING_KEYS = ("id", "title", "ageDays", "sleDays", "flag")
OVER_AGE_KEYS = ("id", "title", "waitDays", "decision", "decided")
RECENT_KEYS = ("at", "spec", "kind", "actor")
AGING_FLAGS = ("over-sle", "near-sle")
SAFE_RISKS = ("on-track",)


def clamp_budget(value) -> int | None:
    """The budget asked, or None when it is outside `MIN_BUDGET..MAX_BUDGET`."""
    if value is None:
        return DEFAULT_BUDGET
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if MIN_BUDGET <= value <= MAX_BUDGET else None


def tokens_of(payload: dict) -> int:
    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    return -(-len(text) // CHARS_PER_TOKEN)


def pick(row: dict, keys: tuple[str, ...]) -> dict:
    return {k: row.get(k) for k in keys}


def listed(items: list, cap: int | None = None, **extra) -> dict:
    """A section: `count` is the total, `items` at most `cap` of them."""
    return {**extra, "count": len(items), "items": list(items if cap is None else items[:cap])}


def _node(payload: dict, path: tuple[str, ...]):
    node = payload
    for key in path[:-1]:
        node = node.get(key) if isinstance(node, dict) else None
    return node if isinstance(node, dict) and isinstance(node.get(path[-1]), list) else None


def fit(payload: dict, budget: int) -> dict:
    """`payload` with its `budget` block, cut from the tails in `CUT_ORDER` until its compact JSON
    fits `budget` tokens; `over: true` when even the empty lists do not."""
    out = json.loads(json.dumps(payload))
    out["budget"] = {"tokens": budget, "used": 0, "truncated": []}
    cuts: dict[str, dict] = {}
    for path in CUT_ORDER:
        node = _node(out, path)
        if node is None:
            continue
        label = ".".join(path)
        while node[path[-1]] and _measure(out) > budget:
            node[path[-1]].pop()
            cut = cuts.setdefault(label, {"section": label, "kept": 0, "dropped": 0})
            cut["dropped"] += 1
            cut["kept"] = len(node[path[-1]])
            out["budget"]["truncated"] = list(cuts.values())
        if _measure(out) <= budget:
            break
    out["budget"]["used"] = _measure(out)
    if out["budget"]["used"] > budget:
        out["budget"]["over"] = True
        out["budget"]["used"] = _measure(out)
    return out


def _measure(payload: dict) -> int:
    """The tokens of the payload with its own `used` figure written in (a fixed point: the
    figure's digits count too)."""
    used = tokens_of(payload)
    for _ in range(3):
        payload["budget"]["used"] = used
        again = tokens_of(payload)
        if again == used:
            break
        used = again
    return used


def activity_summary(events: list[dict], recent: int = CAPS["recent"]) -> dict:
    """`{count, byKind, byActor, recent}` — counts by verb and by person id (`—` for none), and
    the newest events first, names only."""
    by_kind: dict[str, int] = {}
    by_actor: dict[str, int] = {}
    for e in events:
        by_kind[e["kind"]] = by_kind.get(e["kind"], 0) + 1
        who = e.get("actor") or "—"
        by_actor[who] = by_actor.get(who, 0) + 1
    newest = [pick(e, RECENT_KEYS) for e in reversed(events)][:recent]
    return {"count": len(events), "byKind": by_kind, "byActor": by_actor, "recent": newest}


def dues_at_risk(block: dict, cap: int = CAPS["dues"]) -> dict:
    """The `forecast --dues` rows whose risk is not on-track, in queue order."""
    if block.get("status") != "ok":
        return {"status": block.get("status"), "count": 0, "items": []}
    rows = [pick(r, DUE_KEYS) for r in block.get("specs", []) if r.get("risk") not in SAFE_RISKS]
    return listed(rows, cap, status="ok")


def aging_alerts(rows: list[dict], sle_status: str, cap: int = CAPS["aging"]) -> dict:
    """The aging WIP rows flagged over or near the SLE, oldest first."""
    flagged = [pick(r, AGING_KEYS) for r in rows if r.get("flag") in AGING_FLAGS]
    return listed(flagged, cap, status=sle_status)


def integration_risks(alert: dict, cap: int = CAPS["overAge"]) -> dict:
    """`forecast.integration_alert` as risks: `overAge` listed oldest first, `nextRelease` and
    `releaseDue` as they are; nothing when `specs.release` declares neither key."""
    out = dict(alert)
    if "overAge" in alert:
        over = alert["overAge"]
        out["overAge"] = listed([pick(r, OVER_AGE_KEYS) for r in over["specs"]], cap,
                                maxAgeDays=over["maxAgeDays"])
    return out


def expedite_wip(services: list[tuple], limit: int) -> dict:
    """The open expedite specs against `classesOfService.expedite.wipLimit`: `services` is
    `(id, service)` pairs."""
    ids = [sid for sid, s in services if s.get("classOfService") == "expedite"]
    return {"count": len(ids), "limit": limit, "over": len(ids) > limit, "items": ids}

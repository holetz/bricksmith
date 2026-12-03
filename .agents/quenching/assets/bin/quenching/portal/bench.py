"""`cq portal bench` — the reproducible measure behind the project switch.

For each registered project it reads, in this process and with no network: the cold index (a fresh
portal's first read), the index's retained memory (`tracemalloc`, taken first so the timings carry
no tracing cost) and the warm switch — what the interface asks after a project change
(`/api/specs` and `/api/human`) with the index in memory and its TTL expired, so the refs'
signature is compared as it is in a real switch. `suggestedWarm` is the N of `cq portal serve
--warm`: how many of the largest index fit the memory budget.

The specs portal is borrowed (`quenching.common.lent`), never imported.
"""
from __future__ import annotations

import time
import tracemalloc

from quenching.common.lent import borrow
from quenching.common.output import OK, emit, refuse
from quenching.portal import registry
from quenching.portal.registry import PortalRefusal

SPECS = "portal.specs"
SWITCH_BUDGET_MS = 500
WARM_BUDGET_KIB = 256 * 1024
WARM_MIN, WARM_MAX = 1, 8
TOKEN, PORT = "bench", 4321
HEADERS = {"Host": f"127.0.0.1:{PORT}", "X-Quenching-Token": TOKEN}
SWITCH_ROUTES = ("/api/specs", "/api/human")


def suggested_warm(retained_kib: list[int], budget_kib: int = WARM_BUDGET_KIB) -> int:
    """How many indexes of the largest measured size fit the budget, within `WARM_MIN..WARM_MAX`."""
    largest = max(retained_kib, default=0)
    fit = budget_kib // largest if largest else WARM_MAX
    return max(WARM_MIN, min(WARM_MAX, fit))


def _portal(specs, root: str):
    return specs.Portal(root, TOKEN, True, "127.0.0.1", PORT)


def _get(portal, route: str) -> int:
    status, _, _ = portal.handle("GET", route, HEADERS)
    return status


def measure(specs, project: dict, clock=time.perf_counter) -> dict:
    """One project's row. `retainedKiB` is what the index holds after the cold read; `coldMs` the
    cold read; `switchMs` the warm switch; `specs` the rows indexed."""
    root = project["path"]
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        probe = _portal(specs, root)
        probe.warm()
        retained = max(0, tracemalloc.get_traced_memory()[0] - before)
    finally:
        tracemalloc.stop()
    del probe
    portal = _portal(specs, root)
    started = clock()
    warmed = portal.warm()
    cold_ms = (clock() - started) * 1000
    count = len((portal._cache or {}).get("rows") or [])
    if portal._cache:
        portal._cache["at"] = 0  # TTL expired: the switch pays the signature comparison
    started = clock()
    statuses = [_get(portal, route) for route in SWITCH_ROUTES]
    switch_ms = (clock() - started) * 1000
    return {"name": project["name"], "path": root, "specs": count, "ok": warmed
            and all(s == 200 for s in statuses),
            "coldMs": round(cold_ms, 1), "switchMs": round(switch_ms, 1),
            "retainedKiB": retained // 1024}


def _max_rss_kib() -> int | None:
    try:
        import resource
    except ImportError:  # Windows has no `resource`
        return None
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def cmd_bench(args) -> int:
    as_json = bool(args.json)
    specs = borrow(SPECS)
    if specs is None:
        return refuse({"code": "portal-serve-unavailable",
                       "message": "this copy carries no specs portal; `cq portal bench` needs "
                                  "the quenching-specs module"}, as_json)
    try:
        projects = registry.list_projects()
    except PortalRefusal as exc:
        return refuse({"code": exc.code, "message": exc.message}, as_json)
    if args.project:
        projects = [p for p in projects if p["name"] == args.project]
    if not projects:
        return refuse({"code": "portal-no-projects",
                       "message": "no registered project matches; run `cq portal add <folder>`"},
                      as_json)
    rows = [measure(specs, p) for p in projects]
    kib = [r["retainedKiB"] for r in rows]
    result = {"ok": True, "projects": rows, "maxRssKiB": _max_rss_kib(),
              "switchBudgetMs": SWITCH_BUDGET_MS, "budgetKiB": WARM_BUDGET_KIB,
              "suggestedWarm": suggested_warm(kib),
              "switchOk": all(r["ok"] and r["switchMs"] <= SWITCH_BUDGET_MS for r in rows)}
    lines = [f"{r['name']}\t{r['specs']} specs\tcold {r['coldMs']} ms\tswitch {r['switchMs']} ms"
             f"\t{r['retainedKiB']} KiB" for r in rows]
    lines.append(f"suggested --warm {result['suggestedWarm']}; "
                 f"switch ≤ {SWITCH_BUDGET_MS} ms: {'yes' if result['switchOk'] else 'NO'}")
    emit(as_json, result, "\n".join(lines))
    return OK

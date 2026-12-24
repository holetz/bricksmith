"""A spec's effort: the agent's time and the human attention it asks for, two records never added.

`agentEffort: {minutes, via, by, why, date}` and `humanEffort: {decide, review, act, via, by, why,
date}`. A part of the human attention is the ceiling of a closed band (`BANDS`), so its total is a
sum of ceilings. `via` says who fixed the value, `human` or `agent`. The value that stands is the
fixed one (a person's, which no agent replaces, else an agent's), else, for the agent's time,
the history's estimate, else none ("no basis").

The history's estimate (spec 2801) is the agent's time only: a p50/p85 range from the latest
measured specs, by a method a replay of the history picks (`METHODS`), each end scaled by the error
that replay observed on specs that had already finished. Human attention has no measure and no
history: with nothing fixed, the `effort` read alone shows a default ceiling by the task count
(spec 2887), never stored and never summed. Pure and stdlib only; nothing here reads the store."""
from __future__ import annotations

import bisect
import hashlib
import json
import math

from quenching.specs.forecast import departure_of, percentile
from quenching.specs.iterations import _day
from quenching.specs.schema import is_done

AGENT_RECORD, HUMAN_RECORD = "agentEffort", "humanEffort"
RECORDS = (AGENT_RECORD, HUMAN_RECORD)
PARTS = ("decide", "review", "act")
BANDS = (0, 5, 15, 30, 60, 120)
# A week of work without a pause: past it, the item is not one spec.
AGENT_MAX = 7 * 24 * 60
# The one authority an agent may claim: a person said the value in the conversation.
SPOKEN_BY = "human-in-context"
NO_BASIS = "no basis"
UNDERESTIMATES = "the range is known to underestimate"
# The history: the latest measured specs, and the fewest of them that give a number.
RECENT, MIN_GROUP = 200, 10
BUCKETS = ((1, 3, "1-3"), (4, 7, "4-7"), (8, None, "8+"))
# A build under six seconds or over a week is a broken record, not a measure.
MEASURED_MIN = 0.1
# Where the range comes from: all specs, those of the same task band, or of the same complexity
# and band; `-scaled` calibrates each task band by its own error. Simplest first, for ties.
METHODS = ("median", "median-scaled", "tasks", "tasks-scaled", "similar", "similar-scaled")
# The share of a band's specs its p85 should cover, and the middle of it.
COVERED, TARGET = (0.75, 0.92), 0.85
# What an estimate adds to the agent's view, beside `minutes`.
RANGE = ("p50", "p85", "method", "group", "scaledFor", "samples", "examples", "warnings",
         "backtest")


def minutes_of(value) -> int | None:
    """A whole number of minutes, or None."""
    text = str(value).strip() if value is not None else ""
    return int(text) if len(text) <= 9 and text.isascii() and text.isdigit() else None


def band_of(value) -> int | None:
    """The band a part of the attention holds, or None when it is off the scale."""
    minutes = minutes_of(value)
    return minutes if minutes in BANDS else None


def fixed(rec) -> dict:
    """The record as a fixed value: empty when absent or carrying no known `via`."""
    return rec if isinstance(rec, dict) and rec.get("via") in ("human", "agent") else {}


def pinned(rec) -> bool:
    """A person fixed it."""
    return fixed(rec).get("via") == "human"


def _provenance(rec: dict, origin: str | None) -> dict:
    return {"origin": origin, **{k: rec.get(k) or None for k in ("by", "why", "date")}}


def complexity_of(info: dict) -> str | None:
    rec = (info.get("frontmatter") or {}).get("priority")
    value = rec.get("complexity") if isinstance(rec, dict) else None
    return str(value).strip().lower() or None if value else None


def bucket_of(info: dict) -> str | None:
    """The band of the spec's task count; None with no task."""
    count = sum(1 for t in info.get("tasks") or []
                if t.get("kind") == "task" and not t.get("dropped"))
    for low, high, name in BUCKETS:
        if count >= low and (high is None or count <= high):
            return name
    return None


def default_attention(info: dict) -> dict:
    """The ceiling of the attention with nothing fixed: 15 to decide and 15 to review up to 3
    tasks, else (also with none yet) 30 and 30; `act` 0. A descoped task does not count here,
    while it still does in the history's band."""
    live = [t for t in info.get("tasks") or [] if not t.get("descoped")]
    part = 15 if bucket_of({"tasks": live}) == BUCKETS[0][2] else 30
    return {"decide": part, "review": part, "act": 0}


def measured(archived: list[dict], events: dict) -> list[dict]:
    """The history: one row per `done` spec with a measured agent time and a departure, oldest
    first. `start`/`end` bound the instant it left, a bare day covering the whole day, and
    `captured` is the day the spec was written. A time off the scale is left out."""
    rows = []
    for info in archived:
        fm = info.get("frontmatter") or {}
        rec = fm.get("agentTime")
        try:
            minutes = float(rec.get("total")) if isinstance(rec, dict) else 0.0
        except (TypeError, ValueError, OverflowError):
            continue
        if not (is_done(fm) and MEASURED_MIN <= minutes <= AGENT_MAX):
            continue
        mine = events.get(str(info["id"]), [])
        day, via = departure_of(info, mine)
        if not day:
            continue
        at = [e["at"] for e in mine if e["kind"] == "archive"]
        rows.append({"spec": info["id"], "minutes": minutes, "complexity": complexity_of(info),
                     "tasks": bucket_of(info), "start": at[-1] if via == "event" else day,
                     "end": at[-1] if via == "event" else f"{day}T~",
                     "captured": _day(info.get("date") or fm.get("date"))})
    rows.sort(key=lambda r: (r["end"], str(r["spec"])))
    return rows


def similar(rows: list[dict], complexity: str | None, tasks: str | None) -> tuple:
    """`(group, rows)`: the same complexity and task band, else the same complexity, each with at
    least `MIN_GROUP`; else `(None, [])`. It never widens to every spec."""
    same = [r for r in rows if complexity and r["complexity"] == complexity]
    narrow = [r for r in same if tasks and r["tasks"] == tasks]
    if len(narrow) >= MIN_GROUP:
        return {"complexity": complexity, "tasks": tasks}, narrow
    if len(same) >= MIN_GROUP:
        return {"complexity": complexity, "tasks": None}, same
    return None, []


def _quantiles(rows: list[dict]) -> tuple:
    values = [r["minutes"] for r in rows]
    return percentile(values, 50), percentile(values, 85)


def _scaled(quantiles: tuple, factors: tuple) -> tuple[int, int]:
    """`(p50, p85)` in whole minutes, each multiplied by its factor."""
    low = max(1, round(quantiles[0] * factors[0]))
    return low, max(low, math.ceil(quantiles[1] * factors[1] - 1e-9))


def _peers(method: str, pool: list[dict], complexity: str | None, tasks: str | None) -> tuple:
    """`(group, rows, fell back)`: what the method reads for one spec, all of the pool where it
    has no group of `MIN_GROUP` for it."""
    everyone = {"complexity": None, "tasks": None}
    kind = method.removesuffix("-scaled")
    if kind == "tasks":
        band = [r for r in pool if tasks and r["tasks"] == tasks]
        if len(band) >= MIN_GROUP:
            return {**everyone, "tasks": tasks}, band, False
    elif kind == "similar":
        group, rows = similar(pool, complexity, tasks)
        if group:
            return group, rows, False
    return everyone, pool, kind != "median"


def _factors(method: str, finished: list[tuple], tasks: str | None) -> tuple:
    """What the p50 and the p85 are multiplied by so that half and 85% of the finished cases
    fall under them: of the spec's own task band for a `-scaled` method with enough of them."""
    if method.endswith("-scaled"):
        band = [f for f in finished if tasks and f[0] == tasks]
        finished = band if len(band) >= MIN_GROUP else finished
    recent = finished[-RECENT:]
    if len(recent) < MIN_GROUP:
        return 1.0, 1.0
    return percentile([f[1] for f in recent], 50), percentile([f[2] for f in recent], 85)


def _cases(rows: list[dict], cut: str) -> list[tuple]:
    """`(row, key, prior)`: each of the latest specs with what had certainly finished before
    `key`, the instant it left (`departure`) or the day it was written (`capture`)."""
    ends = [r["end"] for r in rows]
    cases = []
    for row in rows[-2 * RECENT:]:
        key = row["start"]
        if cut == "capture":
            key = min(row["captured"], key) if row.get("captured") else None
        prior = rows[:bisect.bisect_left(ends, key)][-RECENT:] if key else []
        if len(prior) >= MIN_GROUP:
            cases.append((row, key, prior))
    return cases


def _ratios(cases: list[tuple], method: str) -> list[tuple]:
    out = []
    for row, _, prior in cases:
        p50, p85 = _quantiles(_peers(method, prior, row["complexity"], row["tasks"])[1])
        out.append((row["tasks"], row["minutes"] / p50, row["minutes"] / p85, p50, p85))
    return out


def _replay(cases: list[tuple], method: str) -> list[tuple]:
    """`(row, under p50, under p85, within 2x)` of each case, oldest first, calibrated only on
    the cases that had finished before its key."""
    ratios = _ratios(cases, method)
    ends = [row["end"] for row, _, _ in cases]
    out = []
    for (row, key, _), ratio in zip(cases, ratios):
        finished = ratios[:bisect.bisect_left(ends, key)]
        low, high = _scaled(ratio[3:], _factors(method, finished, row["tasks"]))
        actual = row["minutes"]
        out.append((row, actual <= low, actual <= high, low / 2 <= actual <= low * 2))
    return out


def _share(hits: list[bool]) -> float | None:
    return round(sum(hits) / len(hits), 3) if hits else None


def _score(results: list[tuple]) -> dict:
    bands = {}
    for _, _, name in BUCKETS:
        mine = [r for r in results if r[0]["tasks"] == name]
        if mine:
            bands[name] = {"samples": len(mine), "p50Coverage": _share([r[1] for r in mine]),
                           "p85Coverage": _share([r[2] for r in mine])}
    return {"samples": len(results), "p50Coverage": _share([r[1] for r in results]),
            "p85Coverage": _share([r[2] for r in results]),
            "within2x": _share([r[3] for r in results]), "bands": bands}


def _rank(results: list[tuple]) -> tuple:
    """Lower is better: the bands off `COVERED`, then the worst band's distance from `TARGET`,
    then fewer specs within 2x. Only a band with `MIN_GROUP` cases is judged."""
    score = _score(results)
    judged = [b["p85Coverage"] for b in score["bands"].values() if b["samples"] >= MIN_GROUP]
    if not judged:
        return 1, 0, 0
    return (sum(not COVERED[0] <= c <= COVERED[1] for c in judged),
            max(abs(c - TARGET) for c in judged), -score["within2x"])


def backtest(rows: list[dict]) -> dict:
    """Each spec predicted from the ones that had left before it. The method is chosen on the
    earlier half of the cases, by coverage per task band, and both cuts are scored on the later
    half alone, so no figure comes from the cases that picked it."""
    cases = _cases(rows, "departure")
    half = len(cases) // 2
    ranked = [(_rank(_replay(cases, m)[:half]), n, m) for n, m in enumerate(METHODS)]
    method = min(ranked)[2]
    later = {str(row["spec"]) for row, _, _ in cases[half:]}
    captured = _replay(_cases(rows, "capture"), method)
    return {"method": method, "chosenOn": half, "scoredOn": len(cases) - half,
            "departure": _score(_replay(cases, method)[half:]),
            "capture": _score([r for r in captured if str(r[0]["spec"]) in later])}


def _others(rows: list[dict], info: dict) -> list[dict]:
    return [r for r in rows if str(r["spec"]) != str(info.get("id"))]


def has_base(rows: list[dict], info: dict) -> bool:
    """Whether the history measured enough to question a value: `MIN_GROUP` specs, and as many
    of the spec's task band where it has one."""
    pool = _others(rows, info)[-RECENT:]
    tasks = bucket_of(info)
    return len(pool) >= MIN_GROUP \
        and (not tasks or sum(r["tasks"] == tasks for r in pool) >= MIN_GROUP)


def _warnings(pool: list[dict], complexity: str | None, tasks: str | None, method: str,
              fell_back: bool, test: dict) -> list[str]:
    found = []
    if sum(bool(complexity) and r["complexity"] == complexity for r in pool) < MIN_GROUP:
        found.append(f"fewer than {MIN_GROUP} measured specs of complexity "
                     f"{complexity or 'unknown'}: the range says nothing about that complexity")
    if fell_back:
        found.append(f"method {method} has no group of {MIN_GROUP} for this spec: the range comes "
                     f"from all measured specs")
    if not tasks:
        found.append("no task count: the range is not adjusted for size")
    short = []
    for cut in ("departure", "capture"):
        band = test[cut]["bands"].get(tasks)
        if band and band["samples"] >= MIN_GROUP and band["p85Coverage"] < COVERED[0]:
            short.append(f"{band['p85Coverage']:.0%} of {band['samples']} at {cut}")
    if short:
        found.append(f"{UNDERESTIMATES} {tasks} tasks: the p85 covered only "
                     f"{' and '.join(short)}")
    return found


def _replayed(others: list[dict], memo: dict) -> tuple:
    """`(backtest, ratios)` of one history, computed once per `memo`."""
    if "all" not in memo:
        test = backtest(others)
        memo["all"] = test, _ratios(_cases(others, "departure"), test["method"])
    return memo["all"]


def estimate(rows: list[dict], info: dict, memo: dict | None = None) -> dict:
    """The agent history of one spec. `minutes` is the p50; with fewer than `MIN_GROUP` measured
    specs every number is None. A caller asking about several specs of one history passes the
    same `memo`, so it is replayed once."""
    others = _others(rows, info)
    pool = others[-RECENT:]
    if len(pool) < MIN_GROUP:
        return {"minutes": None, **dict.fromkeys(RANGE), "samples": len(pool), "examples": [],
                "warnings": []}
    complexity, tasks = complexity_of(info), bucket_of(info)
    shared = memo if memo is not None and len(others) == len(rows) else {}
    test, ratios = _replayed(others, shared)
    method = test["method"]
    group, peers, fell_back = _peers(method, pool, complexity, tasks)
    factors = _factors(method, ratios, tasks)
    p50, p85 = _scaled(_quantiles(peers), factors)
    examples = [{"id": r["spec"], "minutes": round(r["minutes"])} for r in peers[-3:][::-1]]
    return {"minutes": p50, "p50": p50, "p85": p85, "method": method, "group": group,
            "scaledFor": tasks if method.endswith("-scaled") else None, "samples": len(peers),
            "examples": examples,
            "warnings": _warnings(pool, complexity, tasks, method, fell_back, test),
            "backtest": test}


def concluded(rows: list[dict], info: dict, events: list) -> dict:
    """What a done spec is compared with: `{measured, before, times}`. `before` is the range as it
    stood before the build, from what had finished before the day the spec was written (the
    backtest's `capture` cut), so no number knows the result; `before.p50` is None where that was
    not enough, and `times` (measured over that p50) is None with it or with no measure."""
    got = _measured_minutes(info.get("frontmatter") or {})
    minutes = None if got is None else max(1, round(got))
    written = _day(info.get("date") or (info.get("frontmatter") or {}).get("date"))
    day, _ = departure_of(info, events)
    cut = min(filter(None, (written, day)), default=None) if written else None
    before = None
    if cut:
        ends = [r["end"] for r in rows]
        before = {"cut": "capture", "asOf": cut,
                  **{k: v for k, v in estimate(rows[:bisect.bisect_left(ends, cut)], info).items()
                     if k in ("p50", "p85", "method", "group", "samples", "warnings")}}
    p50 = before and before["p50"]
    return {"measured": minutes, "before": before,
            "times": round(minutes / p50, 1) if minutes is not None and p50 else None}


def estimator(rows):
    """`info → estimate` over one history. `rows` may be a function: it is called, once, on the
    first spec asked about."""
    memo: dict = {}
    held: list = []

    def one(info: dict) -> dict:
        if not held:
            held.append(rows() if callable(rows) else rows)
        return estimate(held[0], info, memo)

    return one


def agent_view(rec, history: dict | None = None) -> dict:
    """`{minutes, origin, by, why, date}`; `origin` None is no basis. A history adds its
    `RANGE`, also beside a fixed value."""
    held = fixed(rec)
    spread = {k: history.get(k) for k in RANGE} if history else {}
    minutes = minutes_of(held.get("minutes"))
    if minutes is not None and minutes <= AGENT_MAX:
        base = {"basis": "none"} if held.get("basis") == "none" else {}
        return {"minutes": minutes, **_provenance(held, held["via"]), **base, **spread}
    if history and history.get("minutes") is not None:
        return {"minutes": history["minutes"], **_provenance({}, "history"), **spread}
    return {"minutes": None, **_provenance({}, None), **spread}


def human_view(rec, default: dict | None = None) -> dict:
    """`{decide, review, act, total, origin, by, why, date}`; `total` is None while a part is."""
    held = fixed(rec)
    parts = {k: band_of(held.get(k)) for k in PARTS}
    if any(v is not None for v in parts.values()):
        provenance = _provenance(held, held["via"])
    elif default and any(default.get(k) is not None for k in PARTS):
        parts = {k: default.get(k) for k in PARTS}
        provenance = _provenance({}, "default")
    else:
        provenance = _provenance({}, None)
    whole = all(v is not None for v in parts.values())
    return {**parts, "total": sum(parts.values()) if whole else None, **provenance}


def effort_of(info: dict, history: dict | None = None) -> dict:
    """`{agent, human}` of one spec. `history` is `{agent: …, human: …}`, what stands where
    nothing is fixed: the agent's estimate and the attention's default."""
    fm = info.get("frontmatter") or {}
    history = history or {}
    return {"agent": agent_view(fm.get(AGENT_RECORD), history.get("agent")),
            "human": human_view(fm.get(HUMAN_RECORD), history.get("human"))}


def version_of(view: dict) -> str:
    """What `{agent, human}` showed as fixed, as a token a later write compares. An estimate moves
    with the history and fixes nothing, so it is left out."""
    keys = ("minutes", *PARTS, "origin", "by", "why", "date")
    fixed_sides = [[side.get(k) for k in keys] if side.get("origin") in ("human", "agent") else None
                   for side in (view["agent"], view["human"])]
    return hashlib.sha256(json.dumps(fixed_sides, default=str).encode("utf-8")).hexdigest()[:16]


def _measured_minutes(fm: dict) -> float | None:
    rec = fm.get("agentTime")
    try:
        minutes = float(rec.get("total")) if isinstance(rec, dict) else 0.0
    except (TypeError, ValueError, OverflowError):
        return None
    return minutes if MEASURED_MIN <= minutes <= AGENT_MAX else None


def spec_minutes(info: dict, history=None) -> dict:
    """What one spec brings to a total, `{done, agent, human, range}`: a concluded one the time
    measured, an open one the value that stands (the fixed one, else the history's p50, with its
    estimate in `range`). None is no basis."""
    fm = info.get("frontmatter") or {}
    done = info.get("phase") == "archive" and is_done(fm)
    spread = None
    if done:
        agent = _measured_minutes(fm)
    else:
        agent = agent_view(fm.get(AGENT_RECORD))["minutes"]
        if agent is None and history:
            got = history(info)
            agent, spread = got["minutes"], got if got["minutes"] is not None else None
    return {"done": done, "agent": agent, "human": human_view(fm.get(HUMAN_RECORD))["total"],
            "range": spread}


def _side(rows: list[tuple], side: str) -> dict:
    """`{minutes, done, ahead, noBasis}` of one side; a sum over nothing based is None, never 0."""
    def add(values):
        return round(sum(values)) if values else None
    based = [r for _, r in rows if r[side] is not None]
    return {"minutes": add([r[side] for r in based]),
            "done": add([r[side] for r in based if r["done"]]),
            "ahead": add([r[side] for r in based if not r["done"]]),
            "noBasis": len(rows) - len(based)}


def totals(rows: list[tuple]) -> dict:
    """`{specs, agent, human}` over `(id, spec_minutes)` pairs, one per spec of a scope. The two
    sides are never added. The agent's sum is of p50s; its p85s are not summed: the widest one is
    `largestRange`, with the history's `method` and, where most of the total sits in a task band
    the history underestimates, its warning."""
    agent, ranged = _side(rows, "agent"), [(i, r) for i, r in rows if r["range"]]
    spread = [(r["range"]["p85"], r["range"]["p50"], i) for i, r in ranged]
    widest = max(spread, key=lambda s: s[0]) if spread else None
    short = [(r["agent"], w) for _, r in ranged for w in r["range"]["warnings"]
             if w.startswith(UNDERESTIMATES)]
    warnings = []
    if short and sum(m for m, _ in short) * 2 > (agent["minutes"] or 0):
        warnings = [f"most of the agent total ({round(sum(m for m, _ in short))} of "
                    f"{agent['minutes']} min) is in a band the history underestimates",
                    *sorted({w for _, w in short})]
    return {"specs": len(rows),
            "agent": {**agent, "estimated": len(ranged),
                      "method": ranged[0][1]["range"]["method"] if ranged else None,
                      "largestRange": {"id": widest[2], "p50": widest[1], "p85": widest[0]}
                      if widest else None,
                      "warnings": warnings},
            "human": _side(rows, "human")}


def totals_text(total: dict) -> str:
    """The lines a total is printed in: agent and attention apart, no basis as a count."""
    def side(name, held):
        if held["minutes"] is None:
            return f"{name} {NO_BASIS} ({held['noBasis']} of {total['specs']} specs)"
        parts = f"done {held['done'] or 0}, ahead {held['ahead'] or 0}"
        return (f"{name} {held['minutes']} min ({parts}; {NO_BASIS} in {held['noBasis']} of "
                f"{total['specs']} specs)")
    agent = total["agent"]
    line = f"  effort: {side('agent', agent)}"
    if agent["estimated"]:
        wide = agent["largestRange"]
        line += (f" [sum of p50, method {agent['method']}; widest range p50 {wide['p50']} · p85 "
                 f"{wide['p85']} min, #{wide['id']}]")
    return "\n".join([line, f"  {side('attention', total['human'])}",
                      *(f"  warning: {w}" for w in agent["warnings"])])


def range_text(view: dict) -> str:
    """The history's range with its method and warnings; empty without one."""
    if view.get("p50") is None:
        return ""
    named = [f"method {view['method']}"]
    named += [f"{k} {v}" for k, v in view["group"].items() if v]
    if view["scaledFor"]:
        named.append(f"scaled for {view['scaledFor']} tasks")
    like = ", ".join(f"#{e['id']} {e['minutes']}" for e in view["examples"])
    warned = "".join(f"; warning: {w}" for w in view["warnings"])
    return (f"p50 {view['p50']} · p85 {view['p85']} min, {view['samples']} specs "
            f"({', '.join(named)}): {like}{warned}")


def agent_text(view: dict) -> str:
    spread = range_text(view)
    tail = f" [{spread}]" if spread else ""
    if view["origin"] is None:
        return NO_BASIS
    unbased = ", no base" if view.get("basis") == "none" else ""
    return f"{view['minutes']} min ({view['origin']}{unbased}){tail}"


def human_text(view: dict) -> str:
    if view["origin"] is None:
        return NO_BASIS
    parts = ", ".join(f"{k} {'?' if view[k] is None else view[k]}" for k in PARTS)
    total = "" if view["total"] is None else f" = {view['total']} min"
    return f"{parts}{total} ({view['origin']})"


def effort_line(effort: dict) -> str:
    """The two fields side by side, never summed."""
    return f"agent {agent_text(effort['agent'])} · attention {human_text(effort['human'])}"

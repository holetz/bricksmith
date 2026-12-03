"""A team's iterations and the store's milestones, and the plan of a spec: which iteration it is
committed to and which milestone it delivers.

`specs.iterations` and `specs.milestones` are two lists in the branch store's `quenching.json` (or
in `.agents/quenching.json`, like every specs-axis key). An iteration is `{id, name?, team?, start,
end, handles?: {azure}}` — a sprint or a cadence, a team's or shared when `team` is absent; a
milestone is `{id, name?, due?, team?, handles?: {github}}` — a fixed delivery date. Dates are
`YYYY-MM-DD` days; no hours, no capacity (spec 754 owns the forecast).

A spec references them by two frontmatter keys, `iteration` and `milestone`. Every state here is
derived at read time against a given day (UTC by default): nothing is written back.

`read_iterations`/`read_milestones` never refuse: what is malformed is dropped or kept and reported
as an issue, and `cq specs doctor` decides what each is worth."""
from __future__ import annotations

import datetime as _dt
import re

_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def today() -> str:
    """The UTC day every state is derived against unless the caller names one."""
    return _dt.datetime.now(_dt.timezone.utc).date().isoformat()


def _issue(code: str, key: str, message: str, **extra) -> dict:
    return {"code": code, "message": message, "key": key, **extra}


def _text(value) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _day(value) -> str | None:
    """`value` as a valid `YYYY-MM-DD` day, else None."""
    text = _text(value)
    if not text or not _DAY.match(text):
        return None
    try:
        _dt.date.fromisoformat(text)
    except ValueError:
        return None
    return text


def _entries(raw, key: str, kind: str, issues: list[dict], team_ids: set[str]) -> list[dict]:
    """The objects of one list key carrying a non-blank `id`, the first of each id, with `team`
    normalised and an unknown team kept and reported."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        issues.append(_issue(f"sp-{kind}-malformed", key, f"`{key}` must be a list of objects"))
        return []
    kept: list[dict] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict) or not _text(entry.get("id")):
            issues.append(_issue(f"sp-{kind}-malformed", key,
                                 f"`{key}[{index}]` needs a non-empty `id`", index=index))
            continue
        ident = entry["id"].strip()
        if ident in seen:
            issues.append(_issue(f"sp-{kind}-duplicate-id", key, f"`{key}` declares `{ident}` "
                                 f"more than once; the first one is read", id=ident))
            continue
        seen.add(ident)
        item = {**entry, "id": ident, "team": _text(entry.get("team"))}
        if item["team"] and item["team"] not in team_ids:
            issues.append(_issue(f"sp-{kind}-unknown-team", key, f"{kind} `{ident}` names team "
                                 f"`{item['team']}`, which is no team of the directory",
                                 id=ident, team=item["team"]))
        kept.append(item)
    return kept


def read_iterations(values: dict, teams: list[dict]) -> tuple[list[dict], list[dict]]:
    """`(iterations, issues)` from the merged specs-axis values and the directory's teams.

    A date that is no `YYYY-MM-DD` day, or an `end` before its `start`, drops both dates (the
    iteration reads `undated`); two iterations of the same team — or two shared ones — whose
    windows cross are reported, since a team's current iteration must be one."""
    issues: list[dict] = []
    items = _entries(values.get("iterations"), "iterations", "iteration", issues,
                     {t["id"] for t in teams})
    for item in items:
        start, end = _day(item.get("start")), _day(item.get("end"))
        given = [k for k in ("start", "end") if item.get(k) not in (None, "")]
        bad = [k for k in given if not _day(item.get(k))]
        if bad or (start and end and end < start):
            issues.append(_issue("sp-iteration-bad-dates", "iterations",
                                 f"iteration `{item['id']}`: "
                                 + (f"{', '.join(bad)} is no YYYY-MM-DD day" if bad
                                    else f"end {end} is before start {start}"),
                                 id=item["id"]))
            start = end = None
        item["start"], item["end"] = start, end
    dated = [i for i in items if i["start"] and i["end"]]
    for n, first in enumerate(dated):
        for second in dated[n + 1:]:
            if first["team"] == second["team"] and first["start"] <= second["end"] \
                    and second["start"] <= first["end"]:
                issues.append(_issue("sp-iteration-overlap", "iterations",
                                     f"iterations `{first['id']}` and `{second['id']}` of "
                                     f"{'team ' + first['team'] if first['team'] else 'no team'}"
                                     f" overlap", ids=[first["id"], second["id"]],
                                     team=first["team"]))
    return items, issues


def read_milestones(values: dict, teams: list[dict]) -> tuple[list[dict], list[dict]]:
    """`(milestones, issues)`; a `due` that is no `YYYY-MM-DD` day is dropped and reported."""
    issues: list[dict] = []
    items = _entries(values.get("milestones"), "milestones", "milestone", issues,
                     {t["id"] for t in teams})
    for item in items:
        due = _day(item.get("due"))
        if item.get("due") not in (None, "") and not due:
            issues.append(_issue("sp-milestone-bad-date", "milestones",
                                 f"milestone `{item['id']}`: due is no YYYY-MM-DD day",
                                 id=item["id"]))
        item["due"] = due
    return items, issues


def iteration_state(item: dict, day: str | None = None) -> str:
    """`undated`, `future`, `current` (start..end, inclusive) or `past` on `day`."""
    day = day or today()
    if not item.get("start") or not item.get("end"):
        return "undated"
    if day < item["start"]:
        return "future"
    return "past" if day > item["end"] else "current"


def milestone_state(item: dict, day: str | None = None) -> str:
    """`undated`, `open` (until `due`, inclusive) or `past` on `day`."""
    day = day or today()
    if not item.get("due"):
        return "undated"
    return "past" if day > item["due"] else "open"


def current_iterations(iterations: list[dict], day: str | None = None, *,
                       team: str | None = None, any_team: bool = False) -> list[dict]:
    """The iterations current on `day`: of `team` (None means the shared ones), or of every
    team with `any_team`."""
    return [i for i in iterations if iteration_state(i, day) == "current"
            and (any_team or i.get("team") == team)]


def spec_plan(info: dict, cfg: dict, day: str | None = None) -> dict:
    """The spec's plan: `{iteration, iterationStart, iterationEnd, iterationState,
    iterationTeam, milestone, milestoneDue}`. A key naming nothing the config declares keeps
    its id and leaves the rest null. `milestoneDue` is where a `due` (spec 758) may come from."""
    fm = info.get("frontmatter") or {}
    it_id, ms_id = _text(fm.get("iteration")), _text(fm.get("milestone"))
    it = next((i for i in cfg.get("iterations") or [] if i["id"] == it_id), None)
    ms = next((m for m in cfg.get("milestones") or [] if m["id"] == ms_id), None)
    return {"iteration": it_id,
            "iterationStart": it["start"] if it else None,
            "iterationEnd": it["end"] if it else None,
            "iterationState": iteration_state(it, day) if it else None,
            "iterationTeam": it.get("team") if it else None,
            "milestone": ms_id,
            "milestoneDue": ms["due"] if ms else None}


CURRENT = "@current"


def plan_matches(plan: dict, *, iteration: str | None = None, milestone: str | None = None,
                 current_ids: set[str] | frozenset = frozenset()) -> bool:
    """The one filter rule `list` and the MCP share: `iteration` compares the stored id,
    `@current` matches any id in `current_ids`; `milestone` compares the stored id."""
    if iteration is not None:
        if iteration == CURRENT:
            if plan["iteration"] not in current_ids:
                return False
        elif plan["iteration"] != iteration:
            return False
    return milestone is None or plan["milestone"] == milestone


def _handles(items: list[dict], provider: str) -> dict:
    return {i["id"]: (i.get("handles") or {}).get(provider)
            for i in items if isinstance(i.get("handles"), dict)}


def azure_iteration_paths(iterations: list[dict]) -> dict[str, str]:
    """`{iteration id: Azure iteration path}` for the iterations declaring `handles.azure`."""
    return {k: v.strip() for k, v in _handles(iterations, "azure").items() if _text(v)}


def github_milestone_numbers(milestones: list[dict]) -> dict[str, int]:
    """`{milestone id: GitHub milestone number}` for the milestones declaring a positive
    integer `handles.github`; anything else maps to nothing rather than to a guess."""
    return {k: v for k, v in _handles(milestones, "github").items()
            if isinstance(v, int) and not isinstance(v, bool) and v > 0}


def native_iteration_path(fm: dict, paths: dict[str, str]) -> str | None:
    """The Azure iteration path the spec's `iteration` maps to, or None."""
    return paths.get(_text(fm.get("iteration")) or "")


def native_milestone(fm: dict, numbers: dict[str, int]) -> int | None:
    """The GitHub milestone number the spec's `milestone` maps to, or None."""
    return numbers.get(_text(fm.get("milestone")) or "")

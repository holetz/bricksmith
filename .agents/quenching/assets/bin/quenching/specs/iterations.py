"""The store's milestones, and the plan of a spec: which milestone it delivers.

`specs.milestones` is a list in the branch store's `quenching.json` (or in `.agents/quenching.json`,
like every specs-axis key), and on the git store one element per milestone as well
(`quenching.specs.elements`, `specs/artifacts/_milestones/<id>.json`): the two are read as one
list, the element winning by id (`with_elements`). A milestone is `{id, name?, due?, team?, owner?, doneWhen?, delivered?, order?,
handles?: {github}, motive?, text?,
history?}` — an agreed date, outside the story/feature/epic hierarchy. Dates are `YYYY-MM-DD` days; no hours.

Iterations (sprints) left quenching with spec 2613: a `specs.iterations` list or an `iteration:`
frontmatter key that remains is ignored, never refused, and `cq specs doctor` warns
`sp-iterations-removed` (`iterations_leftover`). A spec references milestones by its `milestones`
list; the older single `milestone` key is read too (`declared_milestones`). Every state here is derived at read time against a given day (UTC by default):
nothing is written back.

`read_milestones` never refuses: what is malformed is dropped or kept and reported as an issue,
and `cq specs doctor` decides what each is worth."""
from __future__ import annotations

import datetime as _dt
import re

from quenching.specs.elements import shadowed, unite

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


def with_elements(values: dict, held: list[dict], unreadable: list[str]) -> tuple[dict, list[dict]]:
    """`(values, issues)`: `values` with `milestones` united with the store's elements, and what
    the union itself has to say — an id declared in both places, an element nobody can read."""
    issues = [_issue("sp-element-unreadable", "milestones",
                     f"the element of milestone `{ident}` on the store branch is no JSON "
                     "object and is not read", id=ident,
                     remedy="fix or remove its file under `specs/artifacts/_milestones/` of the "
                            "store branch") for ident in unreadable]
    for ident in shadowed(values.get("milestones"), held):
        issues.append(_issue("sp-milestone-both", "milestones",
                             f"milestone `{ident}` is an element of the store and also an entry "
                             "of `specs.milestones`; the element is read. An older `cq` recreates "
                             "the entry: update every clone, then delete it", id=ident))
    if held:
        listed = values.get("milestones")
        if listed is not None and not isinstance(listed, list):   # the union would hide it
            issues.append(_issue("sp-milestone-malformed", "milestones",
                                 "`milestones` must be a list of objects"))
        values = {**values, "milestones": unite(listed, held)}
    return values, issues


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
        delivered = _day(item.get("delivered"))
        if item.get("delivered") not in (None, "") and not delivered:
            issues.append(_issue("sp-milestone-bad-date", "milestones",
                                 f"milestone `{item['id']}`: delivered is no YYYY-MM-DD day",
                                 id=item["id"]))
        item["delivered"] = delivered
        item["owner"] = _text(item.get("owner"))
        item["doneWhen"] = done_when(item.get("doneWhen"))
        order = item.pop("order", None)
        if isinstance(order, int) and not isinstance(order, bool) and order > 0:
            item["order"] = order
        elif order is not None:
            issues.append(_issue("sp-milestone-bad-order", "milestones",
                                 f"milestone `{item['id']}`: order is no positive integer",
                                 id=item["id"]))
    return items, issues


def done_when(raw) -> list[dict]:
    """`doneWhen` as `{text, done}` rows: a plain string is an open one, `[x] text` a done one."""
    rows = []
    for entry in raw if isinstance(raw, list) else []:
        if isinstance(entry, dict):
            text, done = _text(entry.get("text")), entry.get("done") is True
        else:
            text, done = _text(entry), False
            if text and text[:3].lower() == "[x]":
                text, done = text[3:].strip() or None, True
        if text:
            rows.append({"text": text, "done": done})
    return rows


def milestone_state(item: dict, day: str | None = None) -> str:
    """`delivered` once it has a delivery day; else `undated`, `open` (until `due`, inclusive)
    or `past` on `day`. Every milestone not delivered still charges its due."""
    day = day or today()
    if item.get("delivered"):
        return "delivered"
    if not item.get("due"):
        return "undated"
    return "past" if day > item["due"] else "open"


def unread_milestone(ident: str, cfg: dict) -> bool:
    """Whether `ident` is missing from the configuration because a read failed, so calling it
    undeclared, or a spec that names it undated, would be a guess."""
    if any(m["id"] == ident for m in cfg.get("milestones") or []):
        return False
    return any(i.get("code") == "sp-store-read-refused"
               or (i.get("code") == "sp-element-unreadable" and i.get("id") == ident)
               for i in cfg.get("planIssues") or [])


def declared_milestones(fm: dict) -> list[str]:
    """The ids of `milestones` and the older `milestone`, in that order, without repeats."""
    raw = fm.get("milestones")
    values = raw if isinstance(raw, list) else str(raw or "").strip("[] ").split(",")
    result = []
    for value in [*values, fm.get("milestone")]:
        ident = _text(str(value).strip().strip("'\"")) if value is not None else None
        if ident and ident not in result:
            result.append(ident)
    return result


def nearest_milestone(ids, cfg: dict) -> dict | None:
    """The not-delivered dated milestone among `ids` with the earliest due, or None."""
    held = [m for m in cfg.get("milestones") or []
            if m["id"] in ids and m.get("due") and not m.get("delivered")]
    return min(held, key=lambda m: (m["due"], m["id"]), default=None)


def spec_plan(info: dict, cfg: dict, day: str | None = None, scope=None) -> dict:
    """The spec's plan: `{milestones, milestone, milestoneDue}`. `milestones` is what the spec
    declares; `milestone` is the one that defines its due (with `scope`, a `ScopeIndex`, that may
    be one it serves only through a feature, an epic or a dependency), else the first declared.
    `day` is kept for the callers' signature; a milestone's due needs none."""
    declared = declared_milestones(info.get("frontmatter") or {})
    reach = scope.for_spec(info.get("id")) if scope else {}
    nearest = nearest_milestone(set(declared) | set(reach), cfg)
    return {"milestones": declared,
            "milestone": nearest["id"] if nearest else (declared[0] if declared else None),
            "milestoneDue": nearest["due"] if nearest else None}


def iterations_leftover(values: dict) -> bool:
    """Whether the merged specs-axis values still declare `specs.iterations` (spec 2613)."""
    return values.get("iterations") is not None


def _handles(items: list[dict], provider: str) -> dict:
    return {i["id"]: (i.get("handles") or {}).get(provider)
            for i in items if isinstance(i.get("handles"), dict)}


def github_milestone_numbers(milestones: list[dict]) -> dict[str, int]:
    """`{milestone id: GitHub milestone number}` for the milestones declaring a positive
    integer `handles.github`; anything else maps to nothing rather than to a guess. The order is
    the precedence `native_milestone` picks by: open before delivered, then the earliest due."""
    ordered = sorted(milestones, key=lambda m: (bool(m.get("delivered")), m.get("due") or "9999"))
    return {k: v for k, v in _handles(ordered, "github").items()
            if isinstance(v, int) and not isinstance(v, bool) and v > 0}


def native_milestone(fm: dict, numbers: dict[str, int]) -> int | None:
    """The provider takes one milestone per item: the number of the declared one that defines
    the due, or None."""
    declared = set(declared_milestones(fm))
    return next((number for ident, number in numbers.items() if ident in declared), None)

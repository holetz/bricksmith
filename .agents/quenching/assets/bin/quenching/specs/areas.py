"""The monorepo's areas, and who answers for a spec: its effective `team`, `area`, `owner`, `assignees`.

`specs.areas` is a list in the branch store's `quenching.json` (or in `.agents/quenching.json`,
like every specs-axis key): an area is `{id, name?, globs, team?}`, the globs repository-relative
paths. Its owning team is `area.team`, else the one team whose `teams[].areas` lists it.

A spec's area is declared (`area:` in its frontmatter) or inferred from the `files:` of its tasks
— and, when no task declares any, from the paths `## Impact` quotes. Its team is declared, or the
owning team of its effective area. Inference is a read-time derivation: nothing here writes, and
`cq specs area <id> --infer` is how an inferred area becomes a stored one.

`read_areas` never refuses: what is malformed is dropped or kept and reported as an issue, and
`cq specs doctor` decides what each is worth."""
from __future__ import annotations

import re
from functools import lru_cache

from quenching.common.paths import repo_path
from quenching.specs.directory import match_actor

_PATH_TOKEN = re.compile(r"`([^`\s]+/[^`\s]*)`")


def _issue(code: str, message: str, **extra) -> dict:
    return {"code": code, "message": message, "key": "areas", **extra}


def _text(value) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def read_areas(values: dict, teams: list[dict]) -> tuple[list[dict], list[dict]]:
    """`(areas, issues)` from the merged specs-axis values and the directory's teams already read.

    `teams[].areas` is checked against the declared areas only once `specs.areas` exists: before
    that, the ids a team lists are a not-yet, never a finding."""
    raw = values.get("areas")
    issues: list[dict] = []
    if raw is None:
        return [], issues
    if not isinstance(raw, list):
        issues.append(_issue("sp-area-malformed", "`areas` must be a list of objects"))
        return [], issues
    team_ids = {t["id"] for t in teams}
    areas: list[dict] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        globs = entry.get("globs") if isinstance(entry, dict) else None
        globs = [g.strip() for g in globs if isinstance(g, str) and g.strip()] \
            if isinstance(globs, list) else []
        if not isinstance(entry, dict) or not _text(entry.get("id")) or not globs:
            issues.append(_issue("sp-area-malformed", f"`areas[{index}]` needs a non-empty `id` "
                                 f"and a non-empty `globs` list", index=index))
            continue
        ident = entry["id"].strip()
        if ident in seen:
            issues.append(_issue("sp-area-duplicate-id", f"`areas` declares `{ident}` more than "
                                 f"once; the first one is read", id=ident))
            continue
        seen.add(ident)
        area = {**entry, "id": ident, "globs": globs, "team": _text(entry.get("team"))}
        if area["team"] and area["team"] not in team_ids:
            issues.append(_issue("sp-area-unknown-team", f"area `{ident}` names team "
                                 f"`{area['team']}`, which is no team of the directory",
                                 id=ident, team=area["team"]))
        areas.append(area)
    by_id = {a["id"]: a for a in areas}
    listed: dict[str, list[str]] = {}
    for team in teams:
        for area_id in team.get("areas") or []:
            if area_id not in by_id:
                issues.append(_issue("sp-team-unknown-area", f"team `{team['id']}` lists area "
                                     f"`{area_id}`, which `specs.areas` does not declare",
                                     key="teams", id=team["id"], area=area_id))
                continue
            listed.setdefault(area_id, []).append(team["id"])
    for area_id, owners in listed.items():
        area = by_id[area_id]
        others = [t for t in owners if t != area["team"]]
        if area["team"] and others:
            issues.append(_issue("sp-area-team-conflict", f"area `{area_id}` belongs to team "
                                 f"`{area['team']}` but team(s) {', '.join(others)} list it",
                                 id=area_id, teams=others))
        elif not area["team"] and len(owners) > 1:
            issues.append(_issue("sp-area-team-conflict", f"area `{area_id}` is listed by "
                                 f"teams {', '.join(owners)}; set `team` on the area",
                                 id=area_id, teams=owners))
        elif not area["team"]:
            area["team"] = owners[0]
    return areas, issues


@lru_cache(maxsize=4096)
def _glob_regex(glob: str) -> re.Pattern:
    """`**` is zero or more whole segments, `*` anything inside one, `?` one character; a glob
    ending in `/` owns everything below it. `fnmatch` does not serve: its `*` crosses `/`."""
    glob = glob.strip()
    glob = (glob[2:] if glob.startswith("./") else glob).lstrip("/")
    if glob.endswith("/"):
        glob += "**"
    out, i = [], 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out.append("(?:[^/]+/)*")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def glob_match(glob: str, path: str) -> bool:
    """`path` (repository-relative, `/`-separated) matches `glob`."""
    return bool(_glob_regex(glob).match(repo_path(path)))


def _specificity(glob: str) -> int:
    return len(re.sub(r"[*?]", "", glob))


@lru_cache(maxsize=64)
def _rules(areas: tuple) -> tuple:
    """`(area id, ((regex, specificity), …))` of each `(id, globs)`, ready to match."""
    return tuple((ident, tuple((_glob_regex(g), _specificity(g)) for g in globs))
                 for ident, globs in areas)


@lru_cache(maxsize=65536)
def _owners(areas: tuple, path: str) -> tuple[str, ...]:
    """What `area_of_path` answers, kept per path: the specs of a store repeat the same few
    thousand paths, and a screen asks for the scope of every spec many times."""
    path = repo_path(path)
    best, owners = -1, []
    for ident, globs in _rules(areas):
        score = max((n for regex, n in globs if regex.match(path)), default=-1)
        if score < 0:
            continue
        if score > best:
            best, owners = score, [ident]
        elif score == best:
            owners.append(ident)
    return tuple(owners)


def _globs_of(areas: list[dict]) -> tuple:
    return tuple((area["id"], tuple(area["globs"])) for area in areas)


def area_of_path(areas: list[dict], path: str) -> list[str]:
    """The ids of the areas owning `path`: the area of its most specific matching glob — several
    only when two areas tie on that glob's specificity; none when no glob matches."""
    return list(_owners(_globs_of(areas), path))


def spec_paths(info: dict) -> list[str]:
    """The paths a spec touches: its tasks' `files:`, else the backticked paths of `## Impact`."""
    paths = [repo_path(f) for t in info.get("tasks") or [] for f in t.get("files") or []]
    if not paths:
        body = (info.get("sections") or {}).get("Impact", {}).get("body", "")
        paths = [repo_path(m) for m in _PATH_TOKEN.findall(body)]
    return list(dict.fromkeys(p for p in paths if p))


def infer_area(areas: list[dict], paths: list[str]) -> dict:
    """`{area, candidates, matched}`: each path votes for the area(s) owning it, the most voted
    wins; a tie leaves `area` null and names the `candidates`. `matched` counts the voting paths."""
    votes: dict[str, int] = {}
    matched = 0
    globs = _globs_of(areas)
    for path in paths:
        owners = _owners(globs, path)
        matched += bool(owners)
        for area_id in owners:
            votes[area_id] = votes.get(area_id, 0) + 1
    if not votes:
        return {"area": None, "candidates": [], "matched": 0}
    top = max(votes.values())
    leaders = [a["id"] for a in areas if votes.get(a["id"]) == top]
    return {"area": leaders[0] if len(leaders) == 1 else None,
            "candidates": leaders if len(leaders) > 1 else [], "matched": matched}


def _person_id(people: list[dict], value) -> str | None:
    """`value` (an id or a handle) as the id of a directory person, or None."""
    found = match_actor(people, override=value) if _text(value) else None
    return found["actor"]["id"] if found and found["actor"] else None


def _ids(value) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [v.strip() for v in str(value).split(",") if v.strip()] if _text(value) else []


def spec_scope(info: dict, cfg: dict) -> dict:
    """The spec's effective scope: `{team, teamVia, area, areaVia, areaCandidates, owner, assignees}`.

    `areaVia` is `declared` or `inferred`; `teamVia` is `declared`, `area` (the owning team of the
    effective area) or `subject` (`subjects.<key>.team` of the subject the spec was born under).
    The singular `assignee`, when it names a directory person, joins `assignees`."""
    fm = info.get("frontmatter") or {}
    areas = cfg.get("areas") or []
    people = cfg.get("people") or []
    area, area_via, candidates = _text(fm.get("area")), None, []
    if area:
        area_via = "declared"
    else:
        found = infer_area(areas, spec_paths(info))
        area, candidates = found["area"], found["candidates"]
        area_via = "inferred" if area else None
    team, team_via = _text(fm.get("team")), None
    if team:
        team_via = "declared"
    else:
        owner_team = next((a.get("team") for a in areas if a["id"] == area), None)
        subject = (cfg.get("subjects") or {}).get(_text(fm.get("subject")) or "", {})
        if owner_team:
            team, team_via = owner_team, "area"
        elif _text(subject.get("team")):
            team, team_via = subject["team"].strip(), "subject"
    assignees = _ids(fm.get("assignees"))
    legacy = _person_id(people, fm.get("assignee"))
    if legacy and legacy not in assignees:
        assignees.append(legacy)
    return {"team": team, "teamVia": team_via, "area": area, "areaVia": area_via,
            "areaCandidates": candidates, "owner": _text(fm.get("owner")),
            "assignees": assignees}


def resolve_person(value: str | None, people: list[dict], actor: dict | None = None) -> str | None:
    """A filter's or a setter's person argument as a person id: `@me` is the current actor,
    an id or a handle is matched against the directory; an unknown value is kept as given."""
    if not _text(value):
        return None
    if value.strip() == "@me":
        return (actor or {}).get("id")
    return _person_id(people, value) or value.strip()


def scope_matches(scope: dict, *, team: str | None = None, area: str | None = None,
                  owner: str | None = None, assignee: str | None = None) -> bool:
    """The one filter rule `list`, `next --front` and the MCP share. `owner`/`assignee` are
    already person ids (`resolve_person`); a filter left None does not narrow."""
    return ((team is None or scope["team"] == team)
            and (area is None or scope["area"] == area)
            and (owner is None or scope["owner"] == owner)
            and (assignee is None or assignee in scope["assignees"]))

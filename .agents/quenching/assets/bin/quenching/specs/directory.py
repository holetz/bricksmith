"""The store's directory of people and teams, and who the current actor is.

`specs.people` and `specs.teams` are two lists in the branch store's `quenching.json` (or in
`.agents/quenching.json`, like every specs-axis key). A person is `{id, name, handles:{github,
azure}, roles}` and never carries an e-mail; a team is `{id, name, members, areas?, scale?}`.
Lists rather than id-keyed maps, because a JSON object loses a duplicate id in silence.

`read_directory` never refuses: what is malformed is dropped or kept and reported as an issue,
and `cq specs doctor` decides what each is worth. `resolve_actor` is the one way the members
of epic 749 (roles, the activity feed) learn who is acting."""
from __future__ import annotations

import os
import re
import subprocess

ROLES = ("po", "agilist", "dev", "reviewer")
ACTOR_ENV = "QUENCHING_ACTOR"
_EMAIL = re.compile(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+")
_NOREPLY = re.compile(r"^(?:\d+\+)?([^@]+)@users\.noreply\.github\.com$", re.IGNORECASE)
_IDENT = re.compile(r"^(.*?)\s*<([^>]*)>")


def _issue(code: str, message: str, **extra) -> dict:
    return {"code": code, "message": message, **extra}


def _text(value) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _entries(raw, key: str, issues: list[dict]) -> list[dict]:
    """The objects of one list key carrying a non-blank `id` and `name`, the first of each id."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        issues.append(_issue("sp-directory-malformed", f"`{key}` must be a list of objects",
                             key=key))
        return []
    kept: list[dict] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict) or not _text(entry.get("id")) or not _text(entry.get("name")):
            issues.append(_issue("sp-directory-malformed", f"`{key}[{index}]` needs a non-empty "
                                 f"`id` and `name`", key=key, index=index))
            continue
        ident = entry["id"].strip()
        if ident in seen:
            issues.append(_issue("sp-directory-duplicate-id", f"`{key}` declares `{ident}` more "
                                 f"than once; the first one is read", key=key, id=ident))
            continue
        seen.add(ident)
        kept.append({**entry, "id": ident, "name": entry["name"].strip()})
    return kept


def _strings(value) -> list[str]:
    return [v.strip() for v in value if isinstance(v, str) and v.strip()] \
        if isinstance(value, list) else []


def _person(entry: dict, issues: list[dict]) -> dict | None:
    """The person as served, or None when its `id` or `name` is an e-mail."""
    def email(field: str) -> None:
        who = entry["id"] if field != "id" else "<the e-mail>"   # the finding never repeats it
        issues.append(_issue("sp-directory-email", f"person `{who}` holds an e-mail in "
                             f"`{field}`; the directory never serves one, so it is left out",
                             key="people", id=who, field=field))

    person = {}
    for key, value in entry.items():
        if key in ("handles", "roles"):
            continue
        if isinstance(value, str) and _EMAIL.search(value):
            email(key)
            if key in ("id", "name"):
                return None
            continue
        person[key] = value
    handles = {}
    raw_handles = entry.get("handles")
    for backend, handle in (raw_handles.items() if isinstance(raw_handles, dict) else ()):
        if _text(handle) is None:
            continue
        if _EMAIL.search(handle):
            email(f"handles.{backend}")
            continue
        handles[backend] = handle.strip()
    person["handles"] = handles
    person["roles"] = _strings(entry.get("roles"))
    for role in person["roles"]:
        if role not in ROLES:
            issues.append(_issue("sp-directory-unknown-role", f"person `{person['id']}` declares "
                                 f"role `{role}`, which is none of {', '.join(ROLES)}",
                                 key="people", id=person["id"], role=role))
    return person


def read_directory(values: dict) -> tuple[list[dict], list[dict], list[dict]]:
    """`(people, teams, issues)` from the merged specs-axis values."""
    issues: list[dict] = []
    people = [p for p in (_person(e, issues) for e in _entries(values.get("people"), "people",
                                                                  issues)) if p]
    known = {p["id"] for p in people}
    teams = []
    for entry in _entries(values.get("teams"), "teams", issues):
        team = {**entry, "members": _strings(entry.get("members"))}
        if "areas" in entry:
            team["areas"] = _strings(entry.get("areas"))
        if "scale" in entry and _text(entry.get("scale")) is None:
            del team["scale"]
        for member in team["members"]:
            if member not in known:
                issues.append(_issue("sp-directory-unknown-member", f"team `{team['id']}` lists "
                                     f"`{member}`, who is no person of the directory",
                                     key="teams", id=team["id"], member=member))
        teams.append(team)
    return people, teams, issues


def _keys(person: dict) -> set[str]:
    return {person["id"].casefold(), *(h.casefold() for h in person.get("handles", {}).values())}


def _one(people: list[dict], test) -> tuple[dict | None, list[str]]:
    hits = [p for p in people if test(p)]
    if len(hits) > 1:
        return None, [p["id"] for p in hits]
    return (hits[0] if hits else None), []


def match_actor(people: list[dict], *, override: str | None = None, name: str | None = None,
                email: str | None = None) -> dict:
    """Who acts, from what is known about the identity — pure. Tried in order: `override` (an
    id or a handle), a GitHub noreply `email` (its handle), the git `name` (an id, a handle or
    the person's name). Two people matching in one step is `ambiguous`, never a guess."""
    steps = []
    if _text(override):
        wanted = override.strip().casefold()
        steps.append(("env", lambda p: wanted in _keys(p)))
    noreply = _NOREPLY.match(email.strip()) if _text(email) else None
    if noreply:
        handle = noreply.group(1).casefold()
        steps.append(("github-noreply",
                      lambda p: (p.get("handles", {}).get("github") or "").casefold() == handle))
    if _text(name):
        wanted_name = name.strip().casefold()
        steps.append(("git-name",
                      lambda p: wanted_name in _keys(p) or p["name"].casefold() == wanted_name))
    for via, test in steps:
        actor, ambiguous = _one(people, test)
        if ambiguous:
            return {"actor": None, "via": via, "ambiguous": ambiguous}
        if actor:
            return {"actor": actor, "via": via, "ambiguous": []}
    return {"actor": None, "via": None, "ambiguous": []}


def git_identity(root: str) -> tuple[str | None, str | None]:
    """`(name, email)` of the git author identity at `root` (it honours `GIT_AUTHOR_*`), or
    `(None, None)` when git has none. Held in memory only: no payload carries the e-mail."""
    try:
        done = subprocess.run(["git", "-C", root, "var", "GIT_AUTHOR_IDENT"],
                              capture_output=True, text=True, encoding="utf-8", check=False)
    except OSError:
        return None, None
    found = _IDENT.match(done.stdout.strip()) if done.returncode == 0 else None
    return (found.group(1) or None, found.group(2) or None) if found else (None, None)


def resolve_actor(root: str, cfg: dict | None = None) -> dict:
    """The current actor against the directory: `{actor, via, ambiguous}` — `actor` is the
    person or None, `via` names the step that matched (`env`, `github-noreply`, `git-name`).
    `QUENCHING_ACTOR` wins over the git identity."""
    if cfg is None:
        from quenching.specs.config import load_config   # config imports this module
        cfg = load_config(root)
    name, email = git_identity(root)
    return match_actor(cfg.get("people") or [], override=os.environ.get(ACTOR_ENV),
                       name=name, email=email)

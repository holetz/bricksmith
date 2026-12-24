"""Projects — the `project` element (`quenching.specs.elements`).

A project is `{id, name, goal?, owner?, state, epics?, milestones?, specs?, text?, history?}`. It
links composites (`epics`: a declared epic or a feature), milestones and loose specs, many to many
and never required: the link lives in the project alone, so a spec or a milestone never says which
project it belongs to. The specs it reaches are computed (`milestone_scope.ScopeIndex`), never
stored.

`specs.projects` is the list a store that holds no elements carries (what a migration to a tracker
leaves in the configuration); on the git store the two are read as one, the element winning by id.

Every function here is pure: the verbs read and write."""
from __future__ import annotations

from quenching.specs.elements import shadowed, unite
from quenching.specs.okrs import writable
from quenching.specs.parse.fields import has_email

STATES = ("active", "paused", "done")
LINKS = ("epics", "milestones", "specs")
TEXTS = ("name", "goal", "owner", "text")


def links(item: dict, key: str) -> list[str]:
    """The ids one link list holds, each once; what is no id is left to `issues`."""
    held = item.get(key)
    if not isinstance(held, list):
        return []
    ids = (str(v).strip().removeprefix("#") for v in held
           if isinstance(v, str) or (isinstance(v, int) and not isinstance(v, bool)))
    return list(dict.fromkeys(i for i in ids if i))


def problems(item: dict) -> tuple[list[str], list[str]]:
    """`(missing, wrong)` of one project."""
    missing = [] if item.get("name") else ["name"]
    wrong: list[str] = []
    if item.get("state", "active") not in STATES:
        wrong.append(f"`state` is one of {', '.join(STATES)}")
    for key in TEXTS:
        value = item.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            wrong.append(f"`{key}` is text")
        elif not writable(value):
            wrong.append(f"`{key}` holds a lone surrogate, which is no text")
        elif has_email(value):
            wrong.append(f"`{key}` takes no e-mail")
    wrong += [f"`{key}` is a list of ids" for key in LINKS
              if item.get(key) is not None and not isinstance(item[key], list)]
    return missing, wrong


def _listed(entry) -> bool:
    return isinstance(entry, dict) and isinstance(entry.get("id"), str) and bool(entry["id"])


def with_elements(declared, held: list[dict]) -> list[dict]:
    """The projects of the configured list and the store's elements as one list, each with its
    `state`; an entry that is no object with an id is left to `issues`."""
    entries, seen = [], set()
    for entry in declared if isinstance(declared, list) else []:
        if _listed(entry) and entry["id"].strip() not in seen:   # the first of an id is read
            seen.add(entry["id"].strip())
            entries.append(entry)
    return [{**p, "state": p.get("state") or "active"} for p in unite(entries, held)]


def issues(declared, held: list[dict], unreadable: list[str]) -> list[dict]:
    """What `doctor` says of the projects: `{code, message, id}` rows."""
    out = [{"code": "sp-element-unreadable", "id": ident,
            "message": f"the element of project `{ident}` on the store branch is no JSON "
                       "object and is not read"} for ident in unreadable]
    if declared is not None and not (isinstance(declared, list)
                                     and all(map(_listed, declared))):
        out.append({"code": "sp-project-malformed", "id": None,
                    "message": "`specs.projects` must be a list of objects with a text `id`"})
    ids = [e["id"].strip() for e in declared if _listed(e)] if isinstance(declared, list) else []
    out += [{"code": "sp-project-duplicate-id", "id": ident,
             "message": f"`specs.projects` declares `{ident}` more than once; the first one is "
                        "read"} for ident in sorted({i for i in ids if ids.count(i) > 1})]
    out += [{"code": "sp-project-both", "id": ident,
             "message": f"project `{ident}` is an element of the store and also an entry of "
                        "`specs.projects`; the element is read"}
            for ident in shadowed(declared, held)]
    for item in with_elements(declared, held):
        missing, wrong = problems(item)
        if missing or wrong:
            said = [f"missing {', '.join(f'`{m}`' for m in missing)}"] if missing else []
            out.append({"code": "sp-project-invalid", "id": item["id"],
                        "message": f"project `{item['id']}`: {'; '.join(said + wrong)}"})
    return out

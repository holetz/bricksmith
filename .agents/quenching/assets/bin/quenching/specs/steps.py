"""Human steps — the `step` element (`quenching.specs.elements`): work no agent builds and somebody
waits for (a definition from another area, an access, an acceptance, a decision).

A step is `{id, name, owner?, due?, specs?, milestones?, projects?, proposed?, closed?, history?}`.
The link lives in the step alone, and one link at least is required: a step nothing waits for is a
task of somebody's list, not of the store. Its state is derived, never stored: `closed` holds
`{outcome, by, date, result}` whole, so two writers never mix two closings, and `proposed` marks one
an agent wrote and no person confirmed. A proposed step holds like an open one.

Every function here is pure: the verbs read and write."""
from __future__ import annotations

from datetime import date

from quenching.specs.okrs import writable
from quenching.specs.parse.epics import parse_items
from quenching.specs.parse.fields import has_email, scalar_break
from quenching.specs.parse.refs import is_remote
from quenching.specs.projects import links

STATES = ("proposed", "open", "done", "dropped")
HOLDING = ("proposed", "open")
LINKS = ("specs", "milestones", "projects")
# How a step is named where the ids of specs are too: a schedule node, a critical path.
NODE = "step:"
MAX_RESULT = 300


def state_of(item: dict) -> str:
    closed = item.get("closed")
    if isinstance(closed, dict):
        return "dropped" if closed.get("outcome") == "dropped" else "done"
    return "proposed" if item.get("proposed") else "open"


def with_state(items: list[dict]) -> list[dict]:
    return [{**item, "state": state_of(item)} for item in items]


def due_of(item: dict) -> str | None:
    try:
        return date.fromisoformat(str(item.get("due"))).isoformat()
    except ValueError:
        return None


def line_problem(value, limit: int | None = None) -> str | None:
    """Why `value` is no public line of text, or None."""
    if not isinstance(value, str) or not writable(value):
        return "is text"
    if scalar_break(value):
        return "takes one line"
    if has_email(value):
        return "takes no e-mail"
    if limit and len(value) > limit:
        return f"takes at most {limit} characters"
    return None


def problems(item: dict) -> tuple[list[str], list[str]]:
    """`(missing, wrong)` of one step."""
    missing = [] if item.get("name") else ["name"]
    wrong = [f"`{key}` {why}" for key in ("name", "owner")
             if item.get(key) is not None and (why := line_problem(item[key]))]
    if item.get("due") is not None and due_of(item) is None:
        wrong.append("`due` is a day, YYYY-MM-DD")
    wrong += [f"`{key}` is a list of ids" for key in LINKS
              if item.get(key) is not None and not isinstance(item[key], list)]
    if not any(links(item, key) for key in LINKS):
        wrong.append("a step names what waits for it: a spec, a milestone or a project")
    closed = item.get("closed")
    if closed is not None and not isinstance(closed, dict):
        wrong.append("`closed` is an object")
    elif closed and (why := line_problem(closed.get("result"), MAX_RESULT)):
        wrong.append(f"the result {why}")
    return missing, wrong


def brief(item: dict) -> dict:
    """One step as a spec, a milestone or a project shows it."""
    closed = item["closed"] if isinstance(item.get("closed"), dict) else {}
    return {"id": item["id"], "name": str(item.get("name") or item["id"]), "state": state_of(item),
            "owner": item.get("owner") or None, "due": due_of(item),
            **({k: closed.get(k) for k in ("by", "date", "result")} if closed else {})}


def said(row: dict) -> str:
    """One `brief` row in one line, for a refusal or a list."""
    return (f"{row['name']} (step {row['id']}, "
            f"{'waits for ' + str(row['owner']) if row['owner'] else 'no owner'}"
            f"{', due ' + row['due'] if row['due'] else ''}"
            f"{', proposed' if row['state'] == 'proposed' else ''})")


def reach(ids: list[str], read) -> set[str]:
    """`ids` and every local spec their composition lists, at any depth: a step on an epic holds
    its stories. `read(ids)` gives `{id: info}`."""
    seen, front = set(ids), list(ids)
    while front:
        found, front = read(front), []
        for info in found.values():
            for item in parse_items(info) if info else ():
                member = str(item["spec"] or "").strip().removeprefix("#")
                if member and not is_remote(member) and member not in seen:
                    seen.add(member)
                    front.append(member)
    return seen


def by_spec(items: list[dict], read) -> dict[str, list[dict]]:
    """`{spec id: the steps it waits for or waited for}`, in the order of `items`."""
    found: dict[str, list[dict]] = {}
    for item in items:
        for spec in reach(links(item, "specs"), read):
            found.setdefault(spec, []).append(item)
    return found


def holding(items: list[dict]) -> list[dict]:
    """The steps nobody has closed: what waits for one of them does not start."""
    return [item for item in items if state_of(item) in HOLDING]


def nodes(items: list[dict]) -> dict[str, dict]:
    """The steps as documents `parse.deps.schedule` reads, by node id: an open one ends on its due,
    a done one on the day it was closed, and a dropped one, as a dropped spec, fixes no date."""
    out = {}
    for item in items:
        row = brief(item)
        day = {"end": row.get("date")} if row["state"] == "done" else {}
        out[NODE + item["id"]] = {
            "phase": "plans" if row["state"] in HOLDING else "archive", "step": row,
            "frontmatter": {"title": row["name"], "target": row["due"], **day,
                            "outcome": "done" if row["state"] == "done" else "abandoned"}}
    return out


def of_scope(items: list[dict], specs, milestones=(), projects=()) -> list[dict]:
    """The steps of a milestone or a project: linked to it, to one of its milestones or to a spec
    of its scope."""
    wanted = {"specs": set(specs), "milestones": set(milestones), "projects": set(projects)}
    return [item for item in items if any(wanted[key].intersection(links(item, key)) for key in LINKS)]


def issues(items: list[dict], unreadable: list[str], specs, milestones, projects) -> list[dict]:
    """What `doctor` says of the steps: `{code, message, id}` rows. The last three are the ids the
    store knows; None for a kind that could not be read."""
    out = [{"code": "sp-element-unreadable", "id": ident,
            "message": f"the element of step `{ident}` on the store branch is no JSON object and "
                       "is not read, so it holds nothing"} for ident in unreadable]
    known = {"specs": specs, "milestones": milestones, "projects": projects}
    for item in items:
        missing, wrong = problems(item)
        if missing or wrong:
            parts = [f"missing {', '.join(f'`{m}`' for m in missing)}"] if missing else []
            out.append({"code": "sp-step-invalid", "id": item["id"],
                        "message": f"step `{item['id']}`: {'; '.join(parts + wrong)}"})
        gone = [f"{key[:-1]} {i}" for key in LINKS if known[key] is not None
                for i in links(item, key) if i not in known[key]]
        if gone and state_of(item) in HOLDING:
            out.append({"code": "sp-step-unknown-link", "id": item["id"],
                        "message": f"step `{item['id']}` names what the store does not hold: "
                                   f"{', '.join(gone)}"})
    return out

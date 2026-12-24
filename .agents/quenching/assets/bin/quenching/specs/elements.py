"""Store elements — one JSON file each, beside the artifacts that belong to no spec:

    specs/artifacts/_<kind>s/<id>.json

The area is the standalone artifact one, so every sync path carries an element, an older `cq`
sharing the clone included. An element is `{"id": …, <fields>, "history": [...]}`; a history row
is `{at, actor, agent, field, from, to, why}`. JSON and not markdown because the store's
frontmatter holds flat scalars only.

This module is the part every kind shares: where an element lives, how it is parsed and rendered,
how a change is recorded and how two writers are merged. A kind is one entry of `KINDS`; the git
store reads and writes it (`list_elements`, `update_element`).

Stdlib only: the backend imports this module."""
from __future__ import annotations

import json
import re

ELEMENTS_ROOT = "specs/artifacts"
KINDS = {"milestone": "_milestones", "okr": "_okrs", "project": "_projects",
         "step": "_steps"}
# The list fields joined item by item, on the `id` of each item, instead of taken whole.
KEYED = ("keyResults",)
# The lists of ids two writers join as sets: what either added stays, what either removed leaves.
SETS = ("epics", "milestones", "projects", "specs")
# An id is a file name: what `ARTIFACT_NAME` admits, less the room `.json` takes.
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,114}$")
_SUFFIX = ".json"


def valid_id(ident: str) -> bool:
    return bool(ID_RE.match(ident or ""))


def prefix(kind: str) -> str:
    return f"{ELEMENTS_ROOT}/{KINDS[kind]}/"


def element_path(kind: str, ident: str) -> str:
    return prefix(kind) + ident + _SUFFIX


def ident_of(kind: str, path: str) -> str | None:
    """The id of an element of `kind` stored at `path`, or None when the path is no such one."""
    start = prefix(kind)
    if not path.startswith(start) or not path.endswith(_SUFFIX):
        return None
    ident = path[len(start):-len(_SUFFIX)]
    return ident if valid_id(ident) else None


def is_element_path(path: str) -> bool:
    return any(ident_of(kind, path) for kind in KINDS)


def parse(text: str | None, ident: str) -> dict | None:
    """The element of one file, its `id` taken from the file name, or None when unreadable."""
    try:
        value = json.loads(text) if text else None
    except ValueError:
        return None
    return {**value, "id": ident} if isinstance(value, dict) else None


def render(element: dict) -> str:
    return json.dumps(element, indent=2, ensure_ascii=False) + "\n"


def _by_id(value) -> dict | None:
    """`{id: item}` of a list of objects with distinct ids ({} for None), or None for any other
    value, which is then treated as a plain field."""
    if value is None:
        return {}
    if not isinstance(value, list):
        return None
    out = {item["id"]: item for item in value
           if isinstance(item, dict) and isinstance(item.get("id"), str)}
    return out if len(out) == len(value) else None


def _moves(field: str, old, new) -> list[tuple]:
    """The `(name, from, to)` changes of one field: the field itself, or, for a keyed list, one
    per item added or removed (`field.id`) and per item field changed (`field.id.name`)."""
    was, now = (_by_id(old), _by_id(new)) if field in KEYED else (None, None)
    if was is None or now is None:
        return [(field, old, new)]
    moves = []
    for ident in {**was, **now}:
        a, b = was.get(ident), now.get(ident)
        if a is None or b is None:
            if a != b:
                moves.append((f"{field}.{ident}", a, b))
            continue
        moves += [(f"{field}.{ident}.{name}", a.get(name), b.get(name))
                  for name in {**a, **b} if a.get(name) != b.get(name)]
    return moves


_JSON_TYPES = {bool: "a boolean", int: "a number", float: "a number", str: "a string",
               dict: "an object"}


def declared_problem(key: str, value) -> str | None:
    """What a write found in `specs.<key>` that is no list of objects, or None. It names the type,
    never the value."""
    if value is None:
        return None
    if not isinstance(value, list):
        return (f"`specs.{key}` is {_JSON_TYPES.get(type(value), 'no list')}, not a list of "
                "objects: it was left as it is")
    odd = sum(not isinstance(item, dict) for item in value)
    return f"`specs.{key}` holds {odd} item(s) that are no object: they were left as they are" \
        if odd else None


def _history(value) -> tuple[list, object]:
    """`(rows, rest)` of a stored `history`: its rows, and what is no row (the whole value when
    it is no list, the odd items of one) for the writer to record, or None."""
    if value in (None, "", []):
        return [], None
    if not isinstance(value, list):
        return [], value
    rows = [row for row in value if isinstance(row, dict)]
    return rows, value if len(rows) < len(value) else None


def revise(before: dict, changes: dict, *, at: str, actor: str | None, agent: bool,
           why: str | None = None) -> tuple[dict, dict]:
    """`(element, replaced)`: `before` with `changes` applied (None clears a field), one history
    row per field whose value really changes, and the previous value of each field that held one.
    """
    out = dict(before)
    history, rest = _history(out.pop("history", None))
    replaced: dict = {}
    if rest is not None:
        replaced["history"] = rest
        history.append({"at": at, "actor": actor, "agent": agent, "field": "history",
                        "from": rest, "to": None, "why": "it was no list of history rows"})
    for field, value in changes.items():
        old = before.get(field)
        if old == value:
            continue
        if value is None:
            out.pop(field, None)
        else:
            out[field] = value
        for name, was, now in _moves(field, old, value):
            if was is not None:
                replaced[name] = was
            history.append({"at": at, "actor": actor, "agent": agent, "field": name,
                            "from": was, "to": now, "why": why})
    if history:
        out["history"] = history
    return out, replaced


def absorb(element: dict, entries: list[dict], *, at: str, actor: str | None,
           agent: bool) -> tuple[dict, dict]:
    """`(element, discarded)` for a write that drops the configuration `entries` of an element:
    the element wins, and each value of an entry that differs from it gets a history row
    (`from` the entry's, `to` the element's). The history rows of an entry join the element's,
    without repeats and in date order; what in it is no row is discarded like a value.
    `discarded` is field -> those values."""
    discarded: dict[str, list] = {}
    rows: list = []
    for entry in entries:
        held, rest = _history(entry.get("history"))
        rows += held
        differing = [(k, v) for k, v in entry.items()
                     if k not in ("id", "history") and v != element.get(k)]
        for k, v in [*differing, ("history", rest)]:
            if v not in (None, "", []) and v not in discarded.get(k, []):
                discarded.setdefault(k, []).append(v)
    history = _union(element.get("history"), rows)
    history += [{"at": at, "actor": actor, "agent": agent, "field": k, "from": v,
                 "to": None if k == "history" else element.get(k),
                 "why": "configuration entry dropped, the element wins"}
                for k, values in discarded.items() for v in values]
    return ({**element, "history": history} if history else element), discarded


def _union(*histories) -> list:
    rows: dict[str, object] = {}
    for history in histories:
        for row in history if isinstance(history, list) else []:
            rows.setdefault(json.dumps(row, sort_keys=True, ensure_ascii=False), row)
    return sorted(rows.values(),
                  key=lambda r: str(r.get("at") or "") if isinstance(r, dict) else "")


def _pick(name: str, was, held, now, conflicts: list[dict]):
    """The value of one field two writers hold: the side that changed it wins; when both did,
    `held` wins and the conflict names the value it replaced."""
    if held != was and now != was and held != now:
        conflicts.append({"field": name, "kept": held, "replaced": now})
    return now if held == was else held


def _join(base: dict, mine: dict, theirs: dict, prefix: str, conflicts: list[dict]) -> dict:
    out: dict = {}
    for field in {**theirs, **mine}:
        if field == "history":
            continue
        was, held, now = base.get(field), mine.get(field), theirs.get(field)
        if field in SETS and all(v is None or isinstance(v, list) for v in (was, held, now)):
            ours, other, old = held or [], now or [], was or []
            joined = [v for v in [*other, *(x for x in ours if x not in other)]
                      if (v in ours and v in other) or v not in old]
            if joined:
                out[field] = joined
            continue
        sides = [_by_id(v) for v in (was, held, now)] if field in KEYED else [None]
        if all(side is not None for side in sides):
            old, ours, other = sides
            value = []
            for ident in {**other, **ours}:
                a, b, c = old.get(ident), ours.get(ident), other.get(ident)
                name = f"{prefix}{field}.{ident}"
                item = (_join(a or {}, b, c, name + ".", conflicts)
                        if b is not None and c is not None else _pick(name, a, b, c, conflicts))
                if item is not None:
                    value.append(item)
        else:
            value = _pick(prefix + field, was, held, now, conflicts)
        if value is not None:
            out[field] = value
    return out


def merge(base: dict | None, mine: dict, theirs: dict) -> tuple[dict, list[dict]]:
    """`(element, conflicts)` of two writes over `base` (None when both created it), field by
    field (`_pick`), and item by item inside a `KEYED` list, so two writers of different items
    keep both. `history` is the union of the rows of both."""
    base = base or {}
    conflicts: list[dict] = []
    out = _join(base, mine, theirs, "", conflicts)
    history = _union(base.get("history"), theirs.get("history"), mine.get("history"))
    if history:
        out["history"] = history
    return out, conflicts


def unite(entries, elements: list[dict]) -> list:
    """The declared list and the elements as one list: an element replaces the entry of its id,
    in place; the rest follow, by id. `entries` that is no list is returned as it stands when
    there is no element, so its reader still reports it."""
    if not elements:
        return entries
    by_id = {e["id"]: e for e in elements}
    out: list = []
    for entry in entries if isinstance(entries, list) else []:
        ident = str(entry.get("id") or "").strip() if isinstance(entry, dict) else ""
        if ident not in by_id:
            out.append(entry)
        elif by_id[ident] is not None:
            out.append(by_id[ident])
            by_id[ident] = None          # a repeated entry is the element's too
    return out + [by_id[i] for i in sorted(by_id) if by_id[i] is not None]


def shadowed(entries, elements: list[dict]) -> list[str]:
    """The ids declared both as an element and in the list."""
    ids = {e["id"] for e in elements}
    return sorted({str(e.get("id") or "").strip() for e in entries
                   if isinstance(e, dict)} & ids) if isinstance(entries, list) else []

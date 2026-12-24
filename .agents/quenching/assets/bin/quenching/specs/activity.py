"""The management activity feed — append-only events kept inside the spec store.

`cq specs push` collapses the `quenching` branch into one parentless commit, so the branch's git
history is no trail. The store's one write path (`GitBackend._store`) therefore records its own
events, derived from what each write changes, under

    specs/events/<YYYY-MM-DD>/<writer>.jsonl

one JSON object per line. `writer` is a token per clone, the unit that serialises writes, so two
writers never append to the same file; the day comes from the event's UTC `at`, so a read over a
period loads only the days it asks for.

An event is `{id, at, kind, spec, actor, via, fields, team?, area?, override?}`. `kind` is the verb (`VERBS`);
`fields` names the frontmatter keys or headings that changed, never their values or bodies;
`actor` is a directory person id or null. No event carries an e-mail or a section body.

Stdlib only: the backend imports this module on every write."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

EVENTS_DIR = "specs/events"
VERBS = ("create", "section", "record", "field", "link", "archive", "restore", "remove")
# Frontmatter keys stamped as records (the schema's `records`, plus the verification policy).
RECORD_KEYS = frozenset({"priority", "refined", "approved", "branch", "pr", "reviewed", "merge",
                         "buildCost", "run", "swept", "released", "outcome", "verification",
                         "costOfDelay", "testCost", "integrationDecision", "okr",
                         "agentTime", "agentEffort", "humanEffort"})
LINK_KEYS = frozenset({"epic", "dependsOn"})
DEFAULT_SINCE = "7d"
_RELATIVE = re.compile(r"^(\d+)([dw])$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def writer_token(seed: str) -> str:
    """Twelve hex characters naming one writer (a clone) without exposing what it hashes."""
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def event_path(at: str, writer: str) -> str:
    return f"{EVENTS_DIR}/{at[:10]}/{writer}.jsonl"


def is_event_path(path: str) -> bool:
    return path.startswith(EVENTS_DIR + "/") and path.endswith(".jsonl")


def path_day(path: str) -> str | None:
    """The `YYYY-MM-DD` partition of an event path, or None for anything else."""
    if not is_event_path(path):
        return None
    day = path[len(EVENTS_DIR) + 1:].split("/", 1)[0]
    return day if _DAY.match(day) else None


def _frontmatter(text: str | None) -> dict:
    if not text:
        return {}
    from quenching.common.frontmatter import parse_frontmatter
    return parse_frontmatter(text)


def _sections(text: str | None) -> dict[str, str]:
    if not text:
        return {}
    from quenching.specs.parse.sections import parse_sections
    from quenching.specs.parse.text import body_after_frontmatter, section_text
    return {h: section_text(h, s["body"]) for h, s in
            parse_sections(body_after_frontmatter(text), compute_filled=False).items()}


def _scalar(value) -> str | None:
    text = str(value).strip() if isinstance(value, (str, int)) else ""
    return text or None


def diff_events(before: str | None, after: str | None, before_phase: str | None,
                after_phase: str | None) -> list[tuple[str, list[str], dict]]:
    """`[(kind, fields, scope)]` for one spec document going from `before` to `after` — None is
    "absent" — and between the two phases. `scope` carries `team`/`area` when the document
    declares them. Only names leave this function, never a value or a body."""
    fm_before, fm_after = _frontmatter(before), _frontmatter(after)
    held = fm_after or fm_before
    scope = {k: v for k in ("team", "area") if (v := _scalar(held.get(k)))}
    if after is None:
        return [("remove", [], scope)] if before is not None else []
    if before is None:
        return [("create", [], scope)]
    out: list[tuple[str, list[str], dict]] = []
    if before_phase != after_phase:
        out.append(("archive" if after_phase == "archive" else "restore", [], scope))
    if before == after:
        return out
    keys = sorted(k for k in set(fm_before) | set(fm_after)
                  if json.dumps(fm_before.get(k), sort_keys=True, default=str)
                  != json.dumps(fm_after.get(k), sort_keys=True, default=str))
    for kind, names in (("record", [k for k in keys if k in RECORD_KEYS]),
                        ("link", [k for k in keys if k in LINK_KEYS]),
                        ("field", [k for k in keys if k not in RECORD_KEYS | LINK_KEYS])):
        if names:
            out.append((kind, names, scope))
    sec_before, sec_after = _sections(before), _sections(after)
    headings = sorted(h for h in set(sec_before) | set(sec_after)
                      if sec_before.get(h) != sec_after.get(h))
    if headings:
        out.append(("section", headings, scope))
    return out


def make_event(*, event_id: str, at: str, kind: str, spec: int, actor: dict,
               fields: list[str], scope: dict, override: dict | None = None) -> dict:
    """One event row: `actor` is the `match_actor` result, of which only the id and `via` stay.
    `override` is the `{role, reason}` a write declared with `--as-role` (spec 756)."""
    person = actor.get("actor") or {}
    event = {"id": event_id, "at": at, "kind": kind, "spec": int(spec),
             "actor": person.get("id"), "via": actor.get("via") if person else None,
             "fields": list(fields), **scope}
    if override:
        event["override"] = {"role": override["role"], "reason": override["reason"]}
    return event


# The role override of the invocation in flight: set by the role guard before a verb runs and
# cleared after it, so every event that verb's writes record carries it.
_OVERRIDE: list = [None]


def set_override(override: dict | None) -> None:
    _OVERRIDE[0] = dict(override) if override else None


def current_override() -> dict | None:
    return _OVERRIDE[0]


def render_lines(events: list[dict]) -> str:
    return "".join(json.dumps(e, ensure_ascii=False, sort_keys=True) + "\n" for e in events)


def parse_lines(text: str) -> tuple[list[dict], int]:
    """`(events, skipped)`: a line that is not a JSON object with `id`, `at` and `kind` is
    skipped and counted, never fatal — the feed is read even when a hand edit broke a line."""
    events, skipped = [], 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            skipped += 1
            continue
        if isinstance(row, dict) and all(isinstance(row.get(k), str) for k in ("id", "at", "kind")):
            events.append(row)
        else:
            skipped += 1
    return events, skipped


def union_lines(base: str, local: str, remote: str) -> str:
    """The remote file plus the lines `local` added over `base` that the remote lacks, compared
    by event `id`."""
    known = {e["id"] for e in parse_lines(base)[0]} | {e["id"] for e in parse_lines(remote)[0]}
    extra = [line for line, row in _rows(local) if row is not None and row["id"] not in known]
    return _joined(remote, extra)


def keep_lines(base: str, local: str, specs: set) -> str:
    """`base` plus the lines `local` added over it whose spec is in `specs`."""
    known = {e["id"] for e in parse_lines(base)[0]}
    extra = [line for line, row in _rows(local)
             if row is not None and row["id"] not in known and row.get("spec") in specs]
    return _joined(base, extra)


def _joined(head: str, lines: list[str]) -> str:
    if not lines:
        return head
    head = head if not head or head.endswith("\n") else head + "\n"
    return head + "".join(line + "\n" for line in lines)


def _rows(text: str):
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            yield line, None
            continue
        yield line, row if isinstance(row, dict) and isinstance(row.get("id"), str) else None



# -- reading the feed ---------------------------------------------------------- #
def parse_when(value: str, now: datetime, end: bool = False) -> str:
    """A bound as a UTC `stamp`: `Nd`/`Nw` back from `now`, a `YYYY-MM-DD` day (its first
    second, or its last with `end`), or an ISO 8601 timestamp. Raises `ValueError`."""
    value = (value or "").strip()
    relative = _RELATIVE.match(value)
    if relative:
        n, unit = int(relative.group(1)), relative.group(2)
        return stamp(now - timedelta(days=n * (7 if unit == "w" else 1)))
    if _DAY.match(value):
        day = datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
        return stamp(day + timedelta(days=1, seconds=-1) if end else day)
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return stamp(moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc))


def filter_events(events: list[dict], *, since: str | None = None, until: str | None = None,
                  spec=None, actor: str | None = None, team: str | None = None,
                  area: str | None = None, kind: str | None = None,
                  members: set | None = None) -> list[dict]:
    """The events inside every filter given. `team` matches the event's `team` or an actor in
    `members` (the team's directory members), since a spec's team is not always declared."""
    out = []
    for e in events:
        if since and e["at"] < since or until and e["at"] > until:
            continue
        if spec is not None and str(e.get("spec")) != str(spec):
            continue
        if actor and e.get("actor") != actor or kind and e["kind"] != kind:
            continue
        if area and e.get("area") != area:
            continue
        if team and e.get("team") != team and e.get("actor") not in (members or set()):
            continue
        out.append(e)
    return out


def _row(event: dict) -> dict:
    return {"actor": None, "via": None, "fields": [], "team": None, "area": None, **event}


def _older_hint(rows: list[dict], omitted: int) -> str:
    """How to read what `limit` left out. `until` is inclusive, so the older page repeats the
    events of its edge second and misses none."""
    page = f"`--until {rows[0]['at']}` reads the older page, " if rows else ""
    return (f"{omitted} older event(s) left out: {page}`--limit {len(rows) + omitted}` returns "
            "the whole period (over MCP, an answer above the size ceiling loses its newest end)")


def activity_payload(root: str, *, since: str | None = DEFAULT_SINCE, until: str | None = None,
                     spec=None, actor: str | None = None, team: str | None = None,
                     area: str | None = None, kind: str | None = None,
                     limit: int | None = None, now: datetime | None = None) -> tuple[dict, dict]:
    """`(payload, refusal)` — the one reader `cq specs activity`, the MCP tool and the portal
    share: `{ok, since, until, count, omitted, skipped, events}`, oldest first. `limit` keeps the
    newest; `count` is what came back, `omitted` the older events left out, with a `hint` when
    there are any. Without `limit` the period comes whole, which is what `specs context`
    counts. `actor` is a person id, a handle or `@me`, resolved as the other person filters."""
    from quenching.specs.backends import open_backend
    from quenching.specs.backends.base import BackendRefusal
    now = now or now_utc()
    try:
        low = parse_when(since, now) if since else None
        high = parse_when(until, now, end=True) if until else None
    except ValueError:
        return {}, {"code": "sp-activity-bad-date", "exit": 2,
                    "message": f"`--since`/`--until` take `7d`, `2w`, `YYYY-MM-DD` or an ISO "
                               f"timestamp; got {since!r}/{until!r}"}
    backend, err = open_backend(root)
    if err:
        return {}, err
    if backend is None:
        return {}, {"code": "sp-activity-no-store", "exit": 2,
                    "message": "this repository declares no specs store, so there is no feed"}
    try:
        events, skipped = backend.list_events(low[:10] if low else None,
                                              high[:10] if high else None)
    except BackendRefusal as exc:
        return {}, exc.err
    members = None
    if team or actor:
        from quenching.specs.config import load_config
        cfg = load_config(root)
    if team:
        members = {m for t in cfg["teams"] if t["id"] == team for m in t["members"]}
    if actor:
        from quenching.specs.areas import resolve_person
        from quenching.specs.directory import resolve_actor
        me = resolve_actor(root, cfg)["actor"] if actor.strip() == "@me" else None
        actor = resolve_person(actor, cfg["people"], me)
        if actor is None:
            return {}, {"code": "sp-unknown-person", "exit": 2,
                        "message": "`--actor @me` needs a current actor: no person of the "
                                   "directory matches this identity — set QUENCHING_ACTOR"}
    rows = filter_events(events, since=low, until=high, spec=spec, actor=actor, team=team,
                         area=area, kind=kind, members=members)
    matched = len(rows)
    if limit is not None and limit >= 0:
        rows = rows[len(rows) - limit:] if limit < len(rows) else rows
    omitted = matched - len(rows)
    return {"ok": True, "since": low, "until": high, "count": len(rows),
            "omitted": omitted, "skipped": skipped,
            **({"hint": _older_hint(rows, omitted)} if omitted else {}),
            "events": [_row(e) for e in rows]}, {}

"""`agent-time` — the active time the agent spent building a spec, from this machine's sessions.

The measure is written to the `agentTime` record, session by session, so a measure from one
machine is added to what another stored and never erases it. A plain write adds a session or grows
it; lowering or dropping one of this machine's takes `--replace`. A record with no `bySession` does
not name its sessions: `--replace` rewrites it only when this machine reproduces its numbers, and
`--overwrite ID` rewrites it anyway. Every record left as it was is listed with the reason. A spec
with no session here, or whose store cannot be read, gets no record and the reason, never a zero.
`--all` covers the concluded (archived) specs in one local write."""
from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from quenching.common.output import FINDINGS, OK
from quenching.session import active_time, spec_sessions
from quenching.session.commands import cache
from quenching.session.opencode_transcript import malformed_rows, opencode_timeline
from quenching.session.transcript import claude_timeline, session_folder, started_in
from quenching.session.worktrees import removed_slot, same_repository
from quenching.specs.backends import open_backend
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.commands.output import Emitter
from quenching.specs.parse.fields import set_frontmatter_record
from quenching.specs.parse.records import record_of

MEASURED = ("total", "elapsed", "sessions", "runtime")
COMPARED = (*MEASURED, "permissionWait", "bySession")
RUNTIMES = {"o": "opencode", "c": "claude"}
KEPT = {"no-detail": "no per-session detail (--replace rewrites it when reproduced here)",
        "not-reproduced": "not reproduced here (--overwrite ID discards the stored numbers)",
        "unreadable-detail": "unreadable per-session detail",
        "no-session-here": "no measurable session on this machine",
        "session-read-shorter": "a session reads shorter or empty here (--replace lowers it)",
        "unreadable-source": "a session store could not be read",
        "unchanged": "unchanged"}
IGNORED = {"no-record": "there is no stored record to overwrite",
           "has-detail": "the record has per-session detail, which --replace lowers",
           "unreadable-spec": "the spec could not be read"}


def _opencode(path: Path, root: Path, seen: dict) -> list:
    """`(spec, session, intervals, unseen, before)` of every attributed OpenCode session of this
    repository. The store says nothing about approvals, so any call of work leaves `unseen` true.
    `before` is what a record with no `bySession` counted: aborted calls left in their messages.
    `seen` takes every session of the repository, attributed or not, and the rows passed over."""
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tables = cache._tables(db)
        if "session_message" not in tables:
            raise sqlite3.DatabaseError("no session_message table this reader knows")
        parents = {sid: row[0] for sid, row in cache._sessions(db, tables).items()}
        specs = spec_sessions.opencode_specs(db, tables, parents, root)
        found = []
        here = spec_sessions.opencode_repository(db, tables, root)
        seen["skipped"] = malformed_rows(db, tables, here)
        for sid in here:
            seen["sessions"][session_key("opencode", sid)] = [("opencode", sid)]
            if specs.get(sid):
                messages, tools = opencode_timeline(db, tables, sid)
                before = [call for call in tools if call[0] != active_time.ABORTED]
                found.append((specs[sid], sid, active_time.active(messages, tools),
                              any(active_time.is_work(name) for name, _, _ in tools),
                              active_time.active(messages, before)))
        return found
    finally:
        db.close()


def clock_of(keys: set, seen: dict) -> dict:
    """`key -> intervals` this machine holds of sessions a record counts, whoever they are now."""
    found: dict = {}
    db = None
    try:
        for key in keys:
            for harness, where in seen["sessions"].get(key, []):
                if harness == "claude":
                    spans = active_time.active(*claude_timeline(where))
                else:
                    if db is None:
                        db = sqlite3.connect(f"file:{seen['database']}?mode=ro", uri=True)
                        tables = cache._tables(db)
                    spans = active_time.active(*opencode_timeline(db, tables, where))
                found[key] = active_time.merge([*found.get(key, []), *spans])
    finally:
        if db is not None:
            db.close()
    return found


def _ran_in(where: str | None, root: Path, known: dict) -> bool:
    """A removed directory is judged by its nearest ancestor still on disk."""
    if where not in known:
        here = Path(where) if where else None
        slot = here is not None and removed_slot(here, root)
        while here is not None and not here.exists() and here != here.parent:
            here = here.parent
        known[where] = slot or (here is not None and same_repository(here, root))
    return known[where]


def _claude(root: Path, seen: dict) -> list:
    """`(spec, path, role, agent, intervals, unseen)` of every attributed Claude Code transcript."""
    files, _, _ = cache.claude_files(None)
    found, known = [], {}
    for role, agent, path in files:
        main = path if role == "main" else session_folder(path).with_suffix(".jsonl")
        if not _ran_in(started_in(main if main.is_file() else path), root, known):
            continue
        name = path.stem if role == "main" else f"{session_folder(path).name}/{path.stem}"
        seen["sessions"].setdefault(session_key("claude", name), []).append(("claude", path))
        # A verifier is not a builder, whatever spec its transcript names.
        if not spec_sessions.is_verifier(agent) and (spec := spec_sessions.claude_spec(path, root)):
            asked: list = []
            intervals = active_time.active(*claude_timeline(path, asked))
            found.append((spec, path, role, agent, intervals, any(map(active_time.is_work, asked))))
    return found


def measure(root: Path, database: Path, seen: dict | None = None) -> tuple[dict, dict]:
    """`(spec -> [(harness, session, intervals, unseen, before)], source -> why unreadable)`.
    `seen` is filled for `clock_of`, and with the count of rows passed over.

    A session is named by what every machine holding a copy of it agrees on, never by a path."""
    unavailable: dict = {}
    opencode, claude = [], []
    seen = {} if seen is None else seen
    seen.update(sessions={}, skipped=0, database=database)
    try:
        if database.is_file():
            opencode = _opencode(database, root, seen)
    except (sqlite3.Error, OSError) as exc:
        unavailable["opencode"] = str(exc)
    try:
        claude = _claude(root, seen)
        if opencode and claude:
            # One harness running through the other writes both stores: count the session once.
            anomalies: list = []
            requests = cache.opencode_requests(database, None, anomalies, attributed=False)[0]
            for _, path, role, agent, _, _ in claude:
                requests += [req for req, _ in cache._claude_file(path, role, agent, anomalies, attributed=False)]
            kept = {r.session for r in cache.dedupe(requests)[0] if r.harness == "claude"}
            mirrored = {r.session for r in requests if r.harness == "claude"} - kept
            claude = [row for row in claude if str(row[1]) not in mirrored]
    except (sqlite3.Error, OSError) as exc:
        unavailable["claude"] = str(exc)
    by_spec: dict = {}
    for spec, sid, intervals, unseen, before in opencode:
        by_spec.setdefault(spec, []).append(("opencode", sid, intervals, unseen, before))
    for spec, path, role, _, intervals, unseen in claude:
        name = path.stem if role == "main" else f"{session_folder(path).name}/{path.stem}"
        by_spec.setdefault(spec, []).append(("claude", name, intervals, unseen, intervals))
    return by_spec, unavailable


def session_key(harness: str, session: str) -> str:
    """The opaque name of one session in the public store: a digest of its random id."""
    return hashlib.sha256(f"{harness}:{session}".encode()).hexdigest()[:12]


def _length(intervals) -> float:
    return sum(end - start for start, end in intervals)


def shares(merged: dict, local: dict, clock: dict) -> dict:
    """`merged` with each elapsed share computed over every session the record keeps. A session this
    machine reads whole takes the clock no earlier one covered; any other keeps its stored share,
    what is left of its clock here counting as covered."""
    spans = {key: active_time.merge([*local.get(key, []), *clock.get(key, [])]) for key in merged}
    whole = {key for key in merged if spans[key] and round(_length(spans[key])) >= merged[key][0]}
    covered = active_time.merge(pair for key in merged if key not in whole for pair in spans[key])
    found = dict(merged)
    for intervals, key in sorted((spans[key], key) for key in whole):
        before = _length(covered)
        covered = active_time.merge([*covered, *intervals])
        found[key] = (merged[key][0], round(_length(covered) - before), *merged[key][2:])
    return found


def entries(sessions: list) -> tuple[dict, set]:
    """`(key -> (seconds, elapsed seconds, runtime, unseen), every key seen)`.

    Copies of one session (the same transcript under two project folders) are one session, the
    union of what each holds. A session's elapsed seconds are those of its intervals no earlier
    session covered, so the entries of one machine add up to the clock they cover."""
    copies: dict = {}
    for harness, session, intervals, unseen, _ in sessions:
        held = copies.setdefault(session_key(harness, session), [[], harness, False])
        held[0] += intervals
        held[2] = held[2] or unseen
    found, seen, covered = {}, set(), []
    keyed = [(active_time.merge(i), key, h, unseen) for key, (i, h, unseen) in copies.items()]
    for intervals, key, harness, unseen in sorted(keyed):
        seen.add(key)
        if not intervals:
            continue
        before = sum(end - start for start, end in covered)
        covered = active_time.merge([*covered, *intervals])
        found[key] = (round(sum(end - start for start, end in intervals)),
                      round(sum(end - start for start, end in covered) - before),
                      harness[0], int(unseen))
    return found, seen


def stored_entries(old: dict) -> dict | None:
    """The entries of a stored record, or None when its `bySession` is absent or unreadable."""
    try:
        found = {}
        for item in str(old["bySession"]).split():
            key, seconds, elapsed, flags = item.split(":")
            found[key] = (int(seconds), int(elapsed), flags[0] if flags[0] in RUNTIMES else "",
                          int(flags[1]))
            if not found[key][2]:
                return None
        return found or None
    except (KeyError, ValueError, IndexError):
        return None


def record(found: dict) -> dict | None:
    """The record of one spec's entries, or None when they hold no measurable time."""
    total = round(sum(e[0] for e in found.values()) / 60, 1)
    if not total:
        return None
    return {"total": total, "elapsed": round(sum(e[1] for e in found.values()) / 60, 1),
            "sessions": len(found),
            "runtime": "+".join(sorted({RUNTIMES[e[2]] for e in found.values()})), "scope": "build",
            "date": datetime.now(timezone.utc).date().isoformat(),
            "permissionWait": "not-discounted" if any(e[3] for e in found.values()) else "none",
            "bySession": " ".join(f"{key}:{s}:{w}:{r}{u}"
                                  for key, (s, w, r, u) in sorted(found.items()))}


def reproduces(old: dict, sessions: list) -> bool:
    """Whether this machine's sessions give a record with no `bySession` its exact numbers, counted
    as they were then: every copy a session, aborted calls left in their messages."""
    timed = [(harness, before) for harness, _, _, _, before in sessions if before]
    if not timed:
        return False
    total = round(sum(end - start for _, i in timed for start, end in i) / 60, 1)
    elapsed = active_time.minutes(active_time.merge(pair for _, i in timed for pair in i))
    runtime = "+".join(sorted({harness for harness, _ in timed}))
    return ((str(total), str(elapsed), str(len(timed)), runtime)
            == tuple(str(old.get(k)) for k in MEASURED))


def combine(old: dict, sessions: list, replace: bool, overwrite: bool, clock=lambda keys: {}) -> tuple:
    """`(record to write or None, why the stored one stays, sessions held above this reading)`."""
    local, seen = entries(sessions)
    if not old:
        return record(local), None, 0
    stored = stored_entries(old)
    held = 0
    if stored is None:
        if "bySession" in old:
            # Unreadable detail is never rewritten: whose sessions it holds is unknown.
            return None, "unreadable-detail", 0
        new = record(local)
        if new is None:
            return None, "no-session-here", 0
        if not overwrite:
            if not replace:
                return None, "no-detail", 0
            if not reproduces(old, sessions):
                return None, "not-reproduced", 0
    else:
        merged = dict(stored)
        for key in seen:
            was, now = stored.get(key), local.get(key)
            if was and not replace and (now is None or now[0] < was[0]):
                held += 1
            elif now is None:
                merged.pop(key, None)
            else:
                # A wait once declared stays declared until the measure is replaced.
                merged[key] = now if replace or not was else (*now[:3], max(now[3], was[3]))
        if not local and not held:
            return None, "no-session-here", 0
        came_in = replace or any(key not in stored or merged[key][0] != stored[key][0] for key in merged)
        mine: dict = {}
        for harness, session, intervals, _, _ in sessions:
            mine.setdefault(session_key(harness, session), []).extend(intervals)
        if not came_in:
            # A plain write moves no number unless a builder's time came in: at most a wait is declared.
            merged = {key: (*stored[key][:3], merged[key][3]) for key in merged}
        elif local:
            merged = shares(merged, mine, clock(set(merged)))
        new = record(merged) if local else None
    if new is None or all(str(new[k]) == str(old.get(k)) for k in COMPARED):
        return None, "unchanged", held
    return new, None, held


def changes(old: dict, new: dict) -> dict:
    """What a new record takes from a stored one: its numbers, and the sessions lowered or removed."""
    was = {k: old.get(k) for k in ("total", "elapsed", "sessions")}
    before, after = stored_entries(old), stored_entries({k: str(v) for k, v in new.items()})
    if before:
        was["lowered"] = sum(1 for key, e in before.items() if key in after and after[key][0] < e[0])
        was["removed"] = sum(1 for key in before if key not in after)
    return was


def _was(was: dict) -> str:
    text = f"was {was['total']} min total, {was['elapsed']} min elapsed, {was['sessions']} session(s)"
    if was.get("lowered") or was.get("removed"):
        text += f"; lowered {was['lowered']}, removed {was['removed']} session(s)"
    return f"  ({text})"


def held_elsewhere(backend) -> dict:
    """session key -> the specs whose stored record already counts it."""
    ids = [str(row["id"]) for row in backend.list_specs()]
    held: dict = {}
    for sid, info in backend.read_specs(ids).items():
        for key in (stored_entries(record_of(info, "agentTime") if info else {}) or {}):
            held.setdefault(key, set()).add(sid)
    return held


def cmd_agent_time(args, root: str, out: Emitter) -> int:
    spec = args.spec or args.spec_id
    if bool(spec) == args.all:
        return out.emit_err(args.json, {"code": "sp-agent-time-scope", "exit": 2,
                                        "message": "name one spec id or pass --all, not both"})
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    ids = [str(spec)] if spec else [str(row["id"]) for row in backend.list_specs(phase="archive")]
    infos = backend.read_specs(ids)
    if spec and not infos.get(str(spec)):
        return out.emit_err(args.json, {"code": "sp-unknown-id", "exit": 2, "id": spec,
                                        "message": f"no spec with id '{spec}'"})
    overwrite = {sid.strip() for value in args.overwrite or [] for sid in value.split(",") if sid.strip()}
    if unnamed := sorted(overwrite - set(ids)):
        return out.emit_err(args.json, {"code": "sp-agent-time-scope", "exit": 2,
                                        "message": "--overwrite names specs outside this run: "
                                                   + ", ".join(unnamed)})
    seen: dict = {"sessions": {}, "skipped": 0}
    sessions, unavailable = measure(Path(root).resolve(), cache.opencode_db(args.opencode_db), seen)
    measured, kept, pending, overwritten = [], [], [], []
    held_by = held_elsewhere(backend) if sessions else {}
    elsewhere: list = []
    unmeasured: dict = {}
    for sid in ids:
        info = infos.get(sid)
        old = record_of(info, "agentTime") if info else {}
        own = sessions.get(sid, [])
        # One session is counted once: a record of another spec that already holds it keeps it.
        mine = stored_entries(old) or {} if old else {}
        others = {key: held_by.get(key, set()) - {sid} for key in entries(own)[1] if key not in mine}
        others = {key: specs for key, specs in others.items() if specs}
        if others:
            own = [row for row in own if session_key(row[0], row[1]) not in others]
            sessions[sid] = own
            elsewhere.append({"id": sid, "sessions": len(others),
                              "in": sorted(set().union(*others.values()))})
        new, why, held = ((None, "unreadable-source" if unavailable else None, 0)
                          if unavailable or not info
                          else combine(old, own, args.replace, sid in overwrite,
                                       lambda keys: clock_of(keys, seen)))
        if sid in overwrite:
            if new and old and "bySession" not in old:
                overwritten.append({"id": sid, "discarded": changes(old, new)})
            else:
                reason = ("unreadable-spec" if not info else "no-record" if not old and not unavailable
                          else "has-detail" if stored_entries(old) else why or "unreadable-source")
                overwritten.append({"id": sid, "ignored": reason})
        if old and (new is None or held):
            local = entries(sessions.get(sid, []))[0]
            kept.append({"id": sid, "why": "session-read-shorter" if held else why, "held": held,
                         "total": old.get("total"), "sessions": old.get("sessions"),
                         "here": {"total": round(sum(e[0] for e in local.values()) / 60, 1),
                                  "sessions": len(local)},
                         "permissionWait": old.get("permissionWait") or "unknown"})
        if new:
            row = {"id": sid, **{k: new[k] for k in (*MEASURED, "permissionWait")}}
            if old:
                row["was"] = changes(old, new)
            measured.append(row)
            pending.append((info, set_frontmatter_record(info["text"], "agentTime", new)))
        elif not old:
            reason = ("unreadable-spec" if not info else "unreadable-source" if unavailable
                      else "held-elsewhere" if others and not sessions.get(sid)
                      else "no-time" if sessions.get(sid) else "no-session")
            unmeasured.setdefault(reason, []).append(sid)
    written = 0
    if args.write and pending:
        try:
            writer = getattr(backend, "write_specs", None)
            if writer is not None:
                writer(pending)
            else:
                for info, text in pending:
                    backend.write_spec(info, text)
            written = len(pending)
        except BackendRefusal as exc:
            if exc.err.get("code") == "sp-read-only":
                raise
            return out.emit_err(args.json, {"code": "sp-agent-time-write-failed", "exit": 2,
                                            "message": str(exc)})
        except Exception as exc:  # noqa: BLE001 — the store's own refusal, reported as one
            return out.emit_err(args.json, {"code": "sp-agent-time-write-failed", "exit": 2,
                                            "message": str(exc)})
    payload = {"ok": True, "write": bool(args.write), "written": written, "measured": measured,
               "kept": kept, "unmeasured": unmeasured, "unavailable": unavailable,
               "overwrite": overwritten, "elsewhere": elsewhere, "skipped": seen["skipped"]}
    lines = [f"  {m['id']:<8}{m['total']:>8} min total {m['elapsed']:>8} min elapsed "
             f"{m['sessions']:>3} session(s)  {m['runtime']}"
             + (_was(m["was"]) if "was" in m else "")
             + ("  (permission wait not discounted)" if m["permissionWait"] != "none" else "")
             for m in measured]
    lines += [f"  {k['id']:<8}kept, {KEPT[k['why']]}: stored {k['total']} min / {k['sessions']} "
              f"session(s), here {k['here']['total']} min / {k['here']['sessions']}"
              + ("  (permission wait unknown)" if k["permissionWait"] == "unknown" else "")
              for k in kept if k["why"] != "unchanged"]
    lines += [f"  {o['id']:<8}--overwrite ignored: {IGNORED.get(o['ignored']) or KEPT[o['ignored']]}"
              if "ignored" in o else
              f"  {o['id']:<8}--overwrite {'discarded' if args.write else 'would discard'} "
              f"the stored numbers{_was(o['discarded'])}"
              for o in overwritten]
    lines += [f"  {e['id']:<8}{e['sessions']} session(s) left out, already in the record of "
              + ", ".join(e["in"]) for e in elsewhere]
    lines.append(f"{'written' if args.write else 'would write'}: {written if args.write else len(measured)}; "
                 f"kept: {len(kept)}; unmeasured: "
                 + (", ".join(f"{why} {len(found)}" for why, found in unmeasured.items()) or "0"))
    if seen["skipped"]:
        lines.append(f"  ! {seen['skipped']} malformed row(s) of the OpenCode store skipped")
    lines += [f"  ! {name} unreadable: {why}" for name, why in unavailable.items()]
    out.emit(args.json, payload, "\n".join(lines))
    return FINDINGS if unavailable else OK

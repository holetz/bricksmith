"""`cache` — the prompt cache a harness actually delivered, in one shape for Claude Code and OpenCode.

Claude Code keeps JSONL transcripts; OpenCode keeps one SQLite database, opened read-only here.
Both reduce to the same request record, so a cold request means the same thing on both: at least
`COLD_FLOOR` tokens of context with more than `COLD_SHARE` of them missed. Claude reports a miss as
a cache write and DeepSeek as plain input, so `missed` is their sum. A request that a resumed or
forked Claude session copied into its own transcript counts once, for the session that made it.

The output is token counts only unless `--usd` asks: no price is applied by default, because the
gateway's rate is not in either store, and tokens are never summed across models. `--usd` adds each
row's list-price estimate from quenching's own table (`session/pricing.json`), `null` for a model
the table does not price. `--session` narrows the scope to one session (the `quenching-cache` bar's
"this chat"). Message content is never selected: `--inflow` takes only sizes, tool names and paths."""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from quenching.common.output import FINDINGS, OK, refuse
from quenching.session import pricing
from quenching.session.commands.cost import _agent_type, _n, _requests, add_usd, money, parse_instant
from quenching.session.transcript import agent_files, projects_root, ran_here, resolve_project_dirs, session_folder

COLD_FLOOR = 5000
COLD_SHARE = 0.5
# A boundary needs this many requests in its bucket: one idle turn is not a cache lifetime.
BOUNDARY_MIN = 10
GAPS = ((2, "<2m"), (5, "2-5m"), (10, "5-10m"), (30, "10-30m"), (60, "30-60m"), (None, ">60m"))
MIRROR_FLOOR = 1000
MIRROR_SHARE = 0.8
MIRROR_WINDOW = 60
SKILL_KEY = "core/skill-guidance"
# Equivalent cost in input tokens: what a request weighs at the published 5-minute multipliers.
EQ_READ = 0.1
EQ_WRITE = 1.25
# Claude Code records its own local notices as assistant turns; no model answered them.
SYNTHETIC = "<synthetic>"
NEVER = datetime.max.replace(tzinfo=timezone.utc)


class Req(NamedTuple):
    harness: str
    session: str
    role: str
    agent: str
    model: str
    at: datetime | None
    input: int
    read: int
    write: int
    write5m: int
    write1h: int
    output: int
    host: str = ""
    spec: str = ""


def _host(path: Path) -> str:
    """The `entrypoint` a Claude Code transcript names (claude-desktop, cli, sdk-ts…), else empty."""
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"entrypoint"' not in line:
                    continue
                try:
                    found = json.loads(line).get("entrypoint")
                except (ValueError, AttributeError):
                    continue
                if isinstance(found, str) and found:
                    return found
    except OSError:
        pass
    return ""


def bare(agent: str) -> str:
    return agent.rsplit(":", 1)[-1].removeprefix("quenching-")


def bucket(minutes: float) -> str:
    return next(label for limit, label in GAPS if limit is None or minutes < limit)


def _ranker(path: Path, written: float):
    """The rank `unique` compares for one record of this transcript: the lowest made the request."""
    session = (session_folder(path) or path.with_suffix("")).name
    name = str(path)
    return lambda forked, when, made_by: (forked, when or NEVER, made_by != session, written, name)


def claude_rows(path: Path, role: str, agent: str, anomalies: list, host: str = "", spec: str = ""):
    """`(Req, origin, line)` for each request of one transcript; `origin` is what `unique` compares."""
    requests = _requests(path, anomalies)
    rank = _ranker(path, path.stat().st_mtime if requests else 0.0)
    for model, usage, when, line, (mid, forked, made_by) in requests.values():
        created = usage.get("cache_creation")
        created = created if isinstance(created, dict) else {}
        req = Req("claude", str(path), role, agent, model, when, _n(usage, "input_tokens"),
                  _n(usage, "cache_read_input_tokens"), _n(usage, "cache_creation_input_tokens"),
                  _n(created, "ephemeral_5m_input_tokens"), _n(created, "ephemeral_1h_input_tokens"),
                  _n(usage, "output_tokens"), host, spec)
        yield req, (mid, rank(forked, when, made_by)), line


def unique(rows) -> list:
    """The `(Req, origin)` rows with each `message.id` kept once, for the session that made the request.

    That is the record with no `forkedFrom`, else the oldest. A copy keeps its timestamp, so a tie goes
    to the transcript the record's own `sessionId` names, then to the one that stopped being written
    first. The usage is the final one, whichever copy holds it. A request with no id merges with none."""
    kept: list = []
    first: dict = {}
    for req, (mid, rank) in rows:
        if not mid or mid not in first:
            if mid:
                first[mid] = (len(kept), rank)
            kept.append(req)
            continue
        n, best = first[mid]
        owner, copy = kept[n], req
        if rank < best:
            owner, copy, first[mid] = req, kept[n], (n, rank)
        if copy.output > owner.output:
            owner = owner._replace(input=copy.input, read=copy.read, write=copy.write, write5m=copy.write5m,
                                   write1h=copy.write1h, output=copy.output)
        kept[n] = owner
    return kept


def _claude_file(path: Path, role: str, agent: str, anomalies: list, attributed: bool = True):
    """`(Req, origin)` for each request a model answered in one transcript, with its host and spec."""
    from quenching.session.spec_sessions import claude_spec    # keep it off the import path
    spec = claude_spec(path) if attributed else ""
    for req, origin, _ in claude_rows(path, role, agent, anomalies, _host(path), spec):
        if req.model != SYNTHETIC:
            yield req, origin


def claude_files(directory: Path | None, named: bool = False) -> tuple:
    """(role, agent, path) for every main and subagent transcript in scope, the source, or why none.

    Without `named` (the caller asks for one session by its id) a directory's scope is its own
    repository; a subagent belongs to the session that launched it. A transcript recorded in both
    spellings of the directory counts once, from its most recent copy."""
    if directory is None:
        root = projects_root()
        dirs = sorted(d for d in root.glob("*") if d.is_dir()) if root.is_dir() else []
        source = str(root)
    else:
        dirs, how = resolve_project_dirs(directory, beyond=named)
        if not dirs:
            return [], None, how
        source = ", ".join(map(str, dirs))
    files: list = []
    for project in dirs:
        files += [("main", "main", main) for main in project.glob("*.jsonl")]
        files += [("subagent", bare(_agent_type(sub)), sub)
                  for folder in project.glob("*/subagents") for sub in agent_files(folder)]
    if directory is not None and not named:
        own = {path.with_suffix(""): ran_here(path, directory) for role, _, path in files if role == "main"}
        # A subagent whose main transcript is gone answers for itself.
        files = [row for row in files if own.get(row[2].with_suffix("") if row[0] == "main" else
                                                 session_folder(row[2])) or
                 (row[0] != "main" and session_folder(row[2]) not in own and ran_here(row[2], directory))]
    if directory is not None and len(dirs) > 1:
        once: dict = {}
        for row in files:
            path = row[2]
            folder = session_folder(path)
            key = path.name if row[0] == "main" else (folder.name, path.relative_to(folder))
            if key not in once or path.stat().st_mtime > once[key][2].stat().st_mtime:
                once[key] = row
        files = list(once.values())
    return files, source, None


def claude_requests(directory: Path | None, anomalies: list, named: bool = False) -> tuple:
    """Every request under the project directories in scope; `directory` None means all of them."""
    files, source, why = claude_files(directory, named)
    reqs = unique(row for role, agent, path in files for row in _claude_file(path, role, agent, anomalies))
    return reqs, source, why


def opencode_db(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    configured = os.environ.get("QUENCHING_OPENCODE_DB")
    if configured:
        return Path(configured).expanduser()
    data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(data) / "opencode" / "opencode.db"


def _tables(db: sqlite3.Connection) -> set:
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _sessions(db: sqlite3.Connection, tables: set) -> dict:
    """session id -> (parent id, agent, directory), both generations of the store."""
    found: dict = {}
    for table in ("session", "session_v2"):
        if table in tables:
            for sid, parent, agent, directory in db.execute(
                    f"SELECT id, parent_id, agent, directory FROM {table}"):  # noqa: S608 — fixed names
                found[sid] = (parent, agent, directory)
    return found


def _inside(sid: str, sessions: dict, directory: Path | None) -> bool:
    """A subagent belongs to the directory of its root session, wherever it ran."""
    if directory is None:
        return True
    seen = set()
    while sid in sessions and sid not in seen:
        seen.add(sid)
        parent, _, where = sessions[sid]
        here = Path(where) if where else None
        if here is not None and (here == directory or directory in here.parents):
            return True
        sid = parent
    return False


# A row that is not JSON reads as an empty one instead of failing the whole query.
_ROW = "iif(json_valid(data), data, '{}')"
TOKENS = (f"json_extract({_ROW}, '$.tokens.input'), json_extract({_ROW}, '$.tokens.cache.read'), "
          f"json_extract({_ROW}, '$.tokens.cache.write'), json_extract({_ROW}, '$.tokens.output'), "
          f"json_extract({_ROW}, '$.tokens.reasoning')")
QUERIES = {
    # OpenCode 2 keeps one row per step; a compaction is a request of its own.
    "session_message": f"SELECT session_id, json_extract({_ROW}, '$.time.created'), "
                       f"json_extract({_ROW}, '$.model.id'), {TOKENS} FROM session_message "
                       "WHERE type IN ('assistant', 'compaction') "
                       f"AND json_type({_ROW}, '$.tokens') = 'object' ORDER BY session_id, seq",
    "message": f"SELECT session_id, json_extract({_ROW}, '$.time.created'), "
               f"json_extract({_ROW}, '$.modelID'), {TOKENS} FROM message "
               f"WHERE json_extract({_ROW}, '$.role') = 'assistant' "
               f"AND json_type({_ROW}, '$.tokens') = 'object' ORDER BY session_id, time_created",
}


def opencode_requests(path: Path, directory: Path | None, anomalies: list, attributed: bool = True) -> tuple:
    """Requests in scope and the skill listing each session in scope was given."""
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tables = _tables(db)
        sessions = _sessions(db, tables)
        kept = [t for t in QUERIES if t in tables]
        if not sessions or not kept:
            anomalies.append({"file": path.name, "line": 0,
                              "message": "no OpenCode session tables this reader knows"})
            return [], []
        reqs = []
        from quenching.session.spec_sessions import opencode_specs
        specs = opencode_specs(db, tables, {sid: row[0] for sid, row in sessions.items()}) if attributed else {}
        for table in kept:
            for sid, created, model, inp, read, write, output, reasoning in db.execute(QUERIES[table]):
                if sid not in sessions or not _inside(sid, sessions, directory):
                    continue
                parent, agent, _ = sessions[sid]
                when = datetime.fromtimestamp(created / 1000, timezone.utc) if created else None
                reqs.append(Req("opencode", sid, "subagent" if parent else "main",
                                bare(agent or "unknown") if parent else "main", model or "unknown", when,
                                inp or 0, read or 0, write or 0, 0, 0, (output or 0) + (reasoning or 0),
                                "opencode", specs.get(sid, "")))
        return reqs, _listings(db, tables, sessions, directory)
    finally:
        db.close()


def _listings(db: sqlite3.Connection, tables: set, sessions: dict, directory: Path | None) -> list:
    if not {"instruction_state", "instruction_blob"} <= tables:
        return []
    blobs = dict(db.execute("SELECT hash, value FROM instruction_blob"))
    rows = []
    for sid, current in db.execute("SELECT session_id, current_values FROM instruction_state"):
        if sid not in sessions or not _inside(sid, sessions, directory):
            continue
        try:
            entries = json.loads(blobs.get(json.loads(current).get(SKILL_KEY)) or "null")
        except (ValueError, TypeError, AttributeError):
            continue
        if isinstance(entries, list) and all(isinstance(e, dict) for e in entries):
            parent, agent, _ = sessions[sid]
            chars = sum(len(str(e.get("name", ""))) + len(str(e.get("description", ""))) for e in entries)
            rows.append(("subagent" if parent else "main", bare(agent or "unknown") if parent else "main",
                         len(entries), chars))
    return rows


def copilot_requests(home: Path, directory: Path | None, anomalies: list) -> tuple:
    """Requests in scope and the anomalies of the read, from the client's ledger and event log.

    The ledger is the request source; each session in scope is named and parented from its own
    event log, and `host` is the client that wrote it. A store the reader cannot open raises
    `CopilotError`, which the command reports as `unavailable`, never as an empty measurement."""
    from quenching.session import copilot
    known = copilot.sessions(home)
    keep = [sid for sid, row in known.items() if directory is None or copilot.in_scope(row, directory)]
    if directory is not None and not keep:
        return []                     # the client's store holds no session for what was asked
    by_session, anomalies_read = copilot.requests(home, keep)
    anomalies.extend(anomalies_read)
    reqs: list = []
    for sid in keep:
        agents, facts = copilot.events(home, sid)
        anomalies.extend(facts.get("anomalies") or [])
        host = facts.get("client") or ""
        for request in by_session.get(sid, []):
            agent = bare(copilot.agent_name(request.agent_id, agents))
            # The request's session key carries the agent: one Copilot session holds the main agent
            # and every subagent, and a gap between two agents is not a prompt-cache gap.
            reqs.append(Req("copilot", f"{sid}/{agent}", "subagent" if request.agent_id else "main",
                            agent, request.model, request.at, request.fresh, request.cache_read,
                            request.cache_write, 0, 0, request.output, host))
    return reqs, anomalies


def _fingerprint(r: Req) -> tuple:
    return (r.input, r.read, r.write, r.output)


def dedupe(reqs: list) -> tuple:
    """Drop the Claude Code session that mirrors an OpenCode one, and say how much was dropped.

    OpenCode running through the Claude harness writes each request into both stores with the same
    token counts a few seconds apart. A Claude session is a mirror when at least `MIRROR_SHARE` of
    its requests (those with `MIRROR_FLOOR` tokens of context or more) match an OpenCode request by
    token tuple within `MIRROR_WINDOW` seconds. The OpenCode session stays: it names the agent."""
    index: dict = {}
    for r in reqs:
        if r.harness == "opencode" and r.at is not None:
            index.setdefault(_fingerprint(r), []).append(r.at)
    claude: dict = {}
    for r in reqs:
        if r.harness == "claude" and _context(r) >= MIRROR_FLOOR:
            claude.setdefault(r.session, []).append(r)
    mirrors = set()
    for session, own in claude.items():
        hits = sum(1 for r in own if r.at is not None and any(
            abs((at - r.at).total_seconds()) <= MIRROR_WINDOW for at in index.get(_fingerprint(r), ())))
        if own and hits / len(own) >= MIRROR_SHARE:
            mirrors.add(session)
    kept = [r for r in reqs if not (r.harness == "claude" and r.session in mirrors)]
    return kept, {"sessions": len(mirrors), "requests": len(reqs) - len(kept)}


def _median(values: list) -> int | None:
    import statistics        # the config registry reaches this module; keep it off the import path
    return int(statistics.median(values)) if values else None


def _context(r: Req) -> int:
    return r.input + r.read + r.write


def equivalent(input: int, read: int, write: int) -> int:
    """Input-token equivalent of a request: `input + 0.1 x read + 1.25 x write`."""
    return round(input + EQ_READ * read + EQ_WRITE * write)


def by_spec(reqs: list) -> list:
    """What each spec's sessions weighed, in the same equivalent tokens; sessions with no spec are left out."""
    grouped: dict = {}
    for r in reqs:
        if not r.spec:
            continue
        row = grouped.setdefault(r.spec, {"spec": r.spec, "sessions": set(), "requests": 0, "input": 0,
                                          "cacheRead": 0, "cacheWrite": 0, "output": 0})
        row["sessions"].add((r.harness, r.session))
        row["requests"] += 1
        row["input"] += r.input
        row["cacheRead"] += r.read
        row["cacheWrite"] += r.write
        row["output"] += r.output
    out = []
    for spec in sorted(grouped, key=int):
        row = grouped[spec]
        row["sessions"] = len(row["sessions"])
        row["equivalent"] = equivalent(row["input"], row["cacheRead"], row["cacheWrite"])
        out.append(row)
    return out


def request_usd(r: Req) -> float | None:
    """One request at list price; a cache write the record did not split prices at 5 minutes."""
    return pricing.usd(r.model, input=r.input, cache_read=r.read, write5m=r.write5m, write1h=r.write1h,
                       write_other=max(0, r.write - r.write5m - r.write1h), output=r.output,
                       prompt_tokens=_context(r))


def prefix(own: list) -> int:
    """The real prefix of a session: its first cache write, or the first request's input when none wrote."""
    for r in own:
        if r.write > 0:
            return r.write
    return own[0].input


def write_split(own: list) -> tuple:
    """(new, rewritten after expiry, rewritten under a changed prefix) cache-write tokens of a session.

    What the previous request left cached (`read + write`) and this one did not read back is lost; a
    write of that size is a rewrite, charged to expiry when the gap reached the 5-minute lifetime and
    to a changed prefix otherwise. Anything beyond is new content, and the first write is all new."""
    new = expired = changed = 0
    for n, cur in enumerate(own):
        if n == 0 or own[n - 1].at is None or cur.at is None:
            new += cur.write
            continue
        prev = own[n - 1]
        lost = max(0, prev.read + prev.write - cur.read)
        rewrite = min(cur.write, lost)
        new += cur.write - rewrite
        if (cur.at - prev.at).total_seconds() >= 300:
            expired += rewrite
        else:
            changed += rewrite
    return new, expired, changed


def summarize(reqs: list, priced: bool = False) -> tuple:
    """Rows per harness/model/role/agent, gap histogram per harness/model/role, cold boundaries."""
    by_session: dict = {}
    for r in reqs:
        by_session.setdefault((r.harness, r.session, r.model), []).append(r)
    rows: dict = {}
    gaps: dict = {}
    for (harness, _, model), own in by_session.items():
        own.sort(key=lambda r: (r.at is None, r.at or datetime.min.replace(tzinfo=timezone.utc)))
        head = own[0]
        row = rows.setdefault((harness, head.host, model, head.role, head.agent), {
            "harness": harness, "host": head.host, "model": model, "role": head.role, "agent": head.agent,
            "sessions": 0, "requests": 0, "input": 0, "cacheRead": 0, "cacheWrite": 0, "write5m": 0,
            "write1h": 0, "output": 0, "readAfterGap5m": 0, "missedAfterGap5to60": 0,
            "writeNew": 0, "writeRewriteExpired": 0, "writeRewritePrefix": 0,
            "_first": [], "_peak": [], "_prefix": [], "_usd": 0.0, "_unpriced": False})
        row["sessions"] += 1
        row["_first"].append(_context(head))
        row["_peak"].append(max(_context(r) for r in own))
        row["_prefix"].append(prefix(own))
        new, expired, changed = write_split(own)
        row["writeNew"] += new
        row["writeRewriteExpired"] += expired
        row["writeRewritePrefix"] += changed
        for key, value in (("requests", len(own)), ("input", sum(r.input for r in own)),
                           ("cacheRead", sum(r.read for r in own)), ("cacheWrite", sum(r.write for r in own)),
                           ("write5m", sum(r.write5m for r in own)), ("write1h", sum(r.write1h for r in own)),
                           ("output", sum(r.output for r in own))):
            row[key] += value
        if priced:
            for r in own:
                cost = request_usd(r)
                row["_unpriced"] = row["_unpriced"] or cost is None
                row["_usd"] += cost or 0.0
        for prev, cur in zip(own, own[1:]):
            if prev.at is None or cur.at is None or _context(cur) < COLD_FLOOR:
                continue
            minutes = (cur.at - prev.at).total_seconds() / 60
            if minutes >= 5:
                row["readAfterGap5m"] += cur.read
                if minutes < 60:
                    row["missedAfterGap5to60"] += cur.input + cur.write
            label = bucket(minutes)
            slot = gaps.setdefault((harness, model, cur.role, label), {"requests": 0, "cold": 0, "coldTokens": 0})
            slot["requests"] += 1
            missed = cur.input + cur.write
            if missed / _context(cur) > COLD_SHARE:
                slot["cold"] += 1
                slot["coldTokens"] += missed
    out_rows = []
    for key in sorted(rows):
        row = rows[key]
        context = row["input"] + row["cacheRead"] + row["cacheWrite"]
        row["equivalent"] = equivalent(row["input"], row["cacheRead"], row["cacheWrite"])
        row["hitRate"] = round(row["cacheRead"] / context, 4) if context else None
        mult = pricing.table()["cacheWrite"]
        # Cache-write cost in input-token equivalents: as recorded, and had every write used one TTL.
        row["ttl"] = {"writeNow": round((row["cacheWrite"] - row["write1h"]) * mult["5m"]
                                        + row["write1h"] * mult["1h"]),
                      "writeAll5m": round(row["cacheWrite"] * mult["5m"]),
                      "writeAll1h": round(row["cacheWrite"] * mult["1h"])}
        row["firstRequestMedian"] = _median(row.pop("_first"))
        row["peakMedian"] = _median(row.pop("_peak"))
        row["prefixMedian"] = _median(row.pop("_prefix"))
        spent, unpriced = row.pop("_usd"), row.pop("_unpriced")
        if priced:
            row["usd"] = None if unpriced else round(spent, 4)
        out_rows.append(row)
    order = {label: n for n, (_, label) in enumerate(GAPS)}
    out_gaps = [{"harness": h, "model": m, "role": ro, "gap": label, **slot,
                 "coldRate": round(slot["cold"] / slot["requests"], 4)}
                for (h, m, ro, label), slot in sorted(gaps.items(), key=lambda i: (i[0][:3], order[i[0][3]]))]
    boundaries: dict = {}
    for g in out_gaps:
        key = (g["harness"], g["model"], g["role"])
        boundaries.setdefault(key, None)
        # Sub-two-minute cold requests are compaction and prefix changes, not expiry.
        if boundaries[key] is None and g["gap"] != "<2m" and g["requests"] >= BOUNDARY_MIN \
                and g["coldRate"] >= COLD_SHARE:
            boundaries[key] = g["gap"]
    return out_rows, out_gaps, [{"harness": h, "model": m, "role": ro, "coldFromGap": b}
                                for (h, m, ro), b in boundaries.items()]


def listing_summary(rows: list) -> list:
    grouped: dict = {}
    for role, agent, entries, chars in rows:
        grouped.setdefault((role, agent), []).append((entries, chars))
    return [{"harness": "opencode", "role": role, "agent": agent, "sessions": len(values),
             "entriesMedian": _median([v[0] for v in values]), "charsMedian": _median([v[1] for v in values]),
             "tokensEstimate": (_median([v[1] for v in values]) or 0) // 4}
            for (role, agent), values in sorted(grouped.items())]


def _copilot_source(args) -> bool:
    """Whether this call reads the Copilot store: `copilot` asked for, or `all` with its home declared.

    The bare `~/.copilot` is never read unasked: a machine that ran the client once keeps that store
    forever, and `all` means "every store that answers this question", not "every store on the
    disk". A Copilot session always exports its home."""
    from quenching.session import copilot
    return args.harness == "copilot" or (
        args.harness == "all" and copilot.wants_copilot(None, getattr(args, "copilot_home", None)))


class Made(NamedTuple):
    """What `unique` keeps of a request when only its maker is asked."""
    mid: str
    path: str
    agent: str
    output: int = 0


def _made_here(path: Path):
    """(message.id, rank) of each request of one transcript, ranked by its last record. Unlike
    `claude_rows` it reads no usage, which `--inflow` does not need and must not fail on."""
    last: dict = {}
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"assistant"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:      # `claude_file` reports it
                    continue
                msg = rec.get("message") if isinstance(rec, dict) and rec.get("type") == "assistant" else None
                mid = msg.get("id") if isinstance(msg, dict) and isinstance(msg.get("content"), list) else None
                if isinstance(mid, str) and mid:     # only what `claude_file` counts can be a copy
                    last[mid] = (bool(rec.get("forkedFrom")), rec.get("timestamp"), rec.get("sessionId"))
        written = path.stat().st_mtime
    except OSError:
        return
    rank = _ranker(path, written)
    for mid, (forked, stamp, made_by) in last.items():
        yield mid, rank(forked, parse_instant(stamp), made_by)


def request_makers(files: list) -> dict:
    """message.id -> (transcript, agent) of the session that made it, by `unique`'s rule, for the ids
    more than one transcript holds; only those transcripts are read a second time to rank them."""
    held: dict = {}     # message.id -> index of the first file holding it
    shared: set = set()
    copies: set = set()
    for n, row in enumerate(files):
        for mid, _ in _made_here(row[2]):
            first = held.setdefault(mid, n)
            if first != n:
                shared.add(mid)
                copies.update((first, n))
    del held

    def contested():
        for n in sorted(copies):
            _, agent, path = files[n]
            name = str(path)
            for mid, rank in _made_here(path):
                if mid in shared:
                    yield Made(mid, name, agent), (mid, rank)

    return {made.mid: (made.path, made.agent) for made in unique(contested())}


def cmd_inflow(args, directory: Path | None, since: datetime | None) -> int:
    """What entered the context by origin and how much of it was re-read (`--inflow`)."""
    from quenching.session.commands import inflow
    anomalies: list = []
    unavailable: dict = {}
    tally = inflow.Tally()
    if _copilot_source(args):
        unavailable["copilot"] = "the Copilot event log is not read by --inflow"
    if args.harness in ("all", "claude"):
        files, _, why = claude_files(directory)
        if why:
            unavailable["claude"] = why
        makers = request_makers(files)     # over every file, so a maker never depends on `--since`
        for _, agent, path in files:
            if since is not None and datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) < since:
                continue
            ids: list = []
            calls, steps = inflow.claude_file(path, anomalies, since, makers, ids)
            tally.add("claude", calls, steps, agent, ids, str(path))
        tally.close()
    if args.harness in ("all", "opencode"):
        path = opencode_db(args.opencode_db)
        if not path.is_file():
            unavailable["opencode"] = f"no OpenCode database at {path}"
        else:
            try:
                db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
                try:
                    sessions = _sessions(db, _tables(db))
                    keep = lambda sid: sid in sessions and _inside(sid, sessions, directory)  # noqa: E731
                    since_ms = int(since.timestamp() * 1000) if since else None
                    for sid, (calls, steps) in inflow.opencode_calls(db, keep, since_ms, anomalies).items():
                        parent, agent, _ = sessions[sid]
                        tally.add("opencode", calls, steps, bare(agent or "unknown") if parent else "main")
                finally:
                    db.close()
            except sqlite3.Error as exc:
                unavailable["opencode"] = f"{path}: {exc}"
    if not tally.rows:
        return refuse({"code": "se-no-usage", "message": "no tool result in scope", "unavailable": unavailable},
                      args.json)
    top = tally.top(args.top)
    out = {"ok": True, "scope": str(directory) if directory else "all", "unit": "tokens, characters / 4",
           "unavailable": unavailable, "inflow": top, "anomalies": anomalies}
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return FINDINGS if anomalies else OK
    print(f"{'harness':<10}{'agent':<16}{'kind':<20}{'calls':>7}{'tokens':>10}{'reread':>13}  origin")
    for r in top:
        print(f"{r['harness']:<10}{r['agent'][:15]:<16}{r['kind']:<20}{r['calls']:>7}{r['tokens']:>10}"
              f"{r['reread']:>13}  {r['origin']}")
    for name, why in unavailable.items():
        print(f"  ! {name} unavailable: {why}")
    return FINDINGS if anomalies else OK


def cmd_cache(args) -> int:
    since = None
    if args.since:
        since = parse_instant(args.since)
        if since is None:
            return refuse({"code": "se-bad-since", "message": f"--since is not an ISO-8601 instant: {args.since}"},
                          args.json)
    directory = None if args.all else Path(args.directory or Path.cwd()).expanduser().resolve()
    if getattr(args, "inflow", False):
        return cmd_inflow(args, directory, since)
    anomalies: list = []
    reqs: list = []
    listings: list = []
    sources: dict = {}
    unavailable: dict = {}
    if args.harness in ("all", "claude"):
        found, source, why = claude_requests(directory, anomalies, bool(getattr(args, "session", None)))
        reqs += found
        if source:
            sources["claude"] = source
        else:
            unavailable["claude"] = why
    if args.harness in ("all", "opencode"):
        path = opencode_db(args.opencode_db)
        if path.is_file():
            try:
                found, listings = opencode_requests(path, directory, anomalies)
                reqs += found
                sources["opencode"] = str(path)
            except sqlite3.Error as exc:
                unavailable["opencode"] = f"{path}: {exc}"
        else:
            unavailable["opencode"] = f"no OpenCode database at {path}"
    if _copilot_source(args):
        from quenching.session import copilot
        home = copilot.home(getattr(args, "copilot_home", None))
        try:
            found, _ = copilot_requests(home, directory, anomalies)
            reqs += found
            sources["copilot"] = str(copilot.store(home))
        except copilot.CopilotError as error:
            unavailable["copilot"] = error.message
        except (OSError, sqlite3.Error) as exc:
            unavailable["copilot"] = f"{home}: {exc}"
    reqs, dedup = dedupe(reqs)
    if since is not None:
        reqs = [r for r in reqs if r.at is not None and r.at >= since]
    session = getattr(args, "session", None)
    if session:
        reqs = [r for r in reqs if session in r.session]
    if not reqs:
        return refuse({"code": "se-no-usage", "message": "no request with usage in scope",
                       "unavailable": unavailable}, args.json)
    priced = bool(getattr(args, "usd", False))
    rows, gaps, boundaries = summarize(reqs, priced)
    out = {"ok": True, "scope": str(directory) if directory else "all", "sources": sources,
           "unavailable": unavailable, "dedup": dedup, "rows": rows, "gaps": gaps, "boundaries": boundaries,
           "skillListing": listing_summary(listings), "bySpec": by_spec(reqs), "anomalies": anomalies}
    if priced:
        out["pricing"] = {"sourceDate": pricing.table()["sourceDate"], "basis": "list price estimate"}
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return FINDINGS if anomalies else OK
    print(f"{'harness':<10}{'host':<15}{'role':<10}{'agent':<18}{'model':<26}{'sess':>6}{'req':>8}{'hit':>7}"
          f"{'first':>8}{'peak':>9}{'prefix':>9}" + (f"{'usd':>12}" if priced else ""))
    for r in rows:
        print(f"{r['harness']:<10}{r['host'][:14]:<15}{r['role']:<10}{r['agent'][:17]:<18}{r['model'][-25:]:<26}{r['sessions']:>6}"
              f"{r['requests']:>8}{(r['hitRate'] or 0):>7.1%}{r['firstRequestMedian']:>8}{r['peakMedian']:>9}{r['prefixMedian']:>9}"
              + (f"{money(r['usd']):>12}" if priced else ""))
    if priced:
        models: dict = {}
        for r in rows:
            add_usd(models.setdefault(r["model"], {}), r["usd"])
        print(f"\nusd per model ({out['pricing']['basis']}; prices of {out['pricing']['sourceDate']}):")
        for model in sorted(models):
            print(f"  {model}: {money(models[model]['usd'])}")
    print("\ncold requests by the gap before them (a model never sums into another):")
    for g in gaps:
        print(f"  {g['harness']:<10}{g['role']:<10}{g['model'][-25:]:<26}{g['gap']:<8}"
              f"{g['cold']:>6}/{g['requests']:<7}{g['coldRate']:>7.1%}")
    for b in boundaries:
        print(f"  boundary {b['harness']} {b['role']} {b['model'][-25:]}: cold from {b['coldFromGap'] or 'no gap measured'}")
    for sp in out["bySpec"]:
        print(f"  spec {sp['spec']:<8}{sp['sessions']:>4} sessions {sp['requests']:>7} req {sp['equivalent']:>12} equivalent tokens")
    for s in out["skillListing"]:
        print(f"  skills {s['role']} {s['agent']}: {s['entriesMedian']} entries, ~{s['tokensEstimate']} tokens always on")
    for name, why in unavailable.items():
        print(f"  ! {name} unavailable: {why}")
    for a in anomalies:
        print(f"  ! {a['file']} line {a['line']}: {a['message']}")
    return FINDINGS if anomalies else OK

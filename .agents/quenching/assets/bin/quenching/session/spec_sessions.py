"""Which spec a session worked on, for both harnesses, inside one repository.

What the session recorded beats what it was told. The strong evidence is a call that works one
spec: its build claim (`claim_acquire`), its worktree (`worktree_acquire`/`worktree_add` with
`spec=`) or one of its tasks (`specs_write(verb="task")`). One spec there is the answer; two or more
leave the session unmeasured, its time never split. Without any, three signals are read: its title
(`Build spec <id>`), its first request (`Spec: <id>`, else `plan/<id>`) and, on Claude Code, the
branches it ran on; signals that disagree leave the session with no spec. A child session with
neither takes its parent's.

Not a builder, so no spec: a verifier and its children; and a session that merged or recorded for a
spec other than its own, or launched a session (at any depth) that works one. A call aimed at
another repository (`root=`, `cd`, `--root`) is about that repository's ids and counts for nothing.
Only ids leave this module, never a title, a prompt or a call."""
from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path

from quenching.common.workref import branch_spec
from quenching.session.transcript import agent_files, session_folder, started_in

TITLE_RE = re.compile(r"^\s*Build spec #?(\d+)\b")
DECLARED_RE = re.compile(r"\bSpec:\s*#?(\d+)\b")
BRANCHED_RE = re.compile(r"\bplan/(\d+)\b")
# The first request of a Claude Code transcript is looked for in this many records.
SPEC_SCAN = 60
_BRANCH_FIELD = re.compile(r'"gitBranch"\s*:\s*"([^"]+)"')
_SHARED_PROJECTS = (None, "", "global")     # OpenCode's bucket for directories outside git
# The calls that work one spec, its evidence: (tool, verb) -> the argument that names the spec.
_EVIDENCE = {("specs_external", "claim_acquire"): "claim_id", ("git_write", "worktree_acquire"): "spec",
             ("git_write", "worktree_add"): "spec", ("specs_write", "task"): "spec"}
# The calls that merge or record a spec: harmless for the session's own, a conductor's for another.
_ACTS = {("specs_write", "record"): "spec", ("specs_write", "promote"): "spec",
         ("git_external", "pr_merge"): "spec", ("git_external", "pr_record"): "spec"}
# A `record` with none of these reads it; `fields: {}` in a script is emptied to a bare key.
_RECORD_WRITES = ("fields", "by", "supersede")
_RECORD_WRITE = re.compile(rf"(?:^|,)\s*[\"']?(?:{'|'.join(_RECORD_WRITES)})[\"']?\s*(?:[:,]|$)")
_TOOLS = "|".join(sorted({tool for tool, _ in (*_EVIDENCE, *_ACTS)}))
# One such call inside a Code Mode script, whatever name the script gave the namespace.
_SCRIPT_CALL = re.compile(rf"\b(?:{_TOOLS})(?![\w])[\"'\]]*\s*\(\s*\{{")
# A string literal, or a bracket outside one.
_LEXEME = re.compile(r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|[{}\[\]()]""", re.DOTALL)
_PLAIN = re.compile(r"""^.[\w#./~ -]{0,200}.$""")
_VERB_ARG = re.compile(r"\bverb[\"']?\s*:\s*[\"'](\w+)[\"']")
# The same calls on the CLI, for a session with no server. Only a command in command position: the
# same words inside a quoted string or a search are not a call.
_CQ = (r"(?:^|&&|;)[ \t]*(?:python3?[ \t]+)?(?:[^\s\"';|&]*/)?cq(?:\.cmd)?[ \t]+"
       r"(?:--root[ \t=]+(?P<root>\S+)[ \t]+)?")
_SHELL = tuple((acts, re.compile(_CQ + tail, re.MULTILINE)) for acts, tail in (
    (False, r"specs[ \t]+claim[ \t]+acquire[ \t]+(?P<id>\d+)\b"),
    (False, r"git[ \t]+worktree[ \t]+(?:acquire|add)\b[^\n;&|]*?--spec[ \t=]+(?P<id>\d+)\b"),
    (False, r"specs[ \t]+task[ \t]+(?:--spec[ \t=]+)?(?P<id>\d+)\b"),
    (True, r"specs[ \t]+promote[ \t]+(?:--spec[ \t=]+)?(?P<id>\d+)\b"),
    # A `record` with no field reads it: only one that carries a value records.
    (True, r"specs[ \t]+record[ \t]+(?:--spec[ \t=]+)?(?P<id>\d+)\b"
           r"(?=(?:\\\n|[^\n;&|])*?(?:--(?:set|supersede|by|field)\b|[ \t][A-Za-z_]\w*=))"),
    (True, r"git[ \t]+pr[ \t]+(?:merge|record)\b[^\n;&|]*?--spec[ \t=]+(?P<id>\d+)\b")))
_CD = re.compile(r"(?:^|&&|;)[ \t]*cd[ \t]+(\"[^\"\n]*\"|'[^'\n]*'|[^\s;&|]+)", re.MULTILINE)
_SHELL_VAR = re.compile(r"(?:^|;|&&)[ \t]*(?:export[ \t]+)?(\w+)=(\"[^\"\n$]*\"|'[^'\n]*'|[^\s;&|$\"']+)",
                        re.MULTILINE)
_SHELL_TOOLS = ("bash", "shell", "powershell")
VERIFIER = "spec-verifier"
# Spares decoding every other call: what the text of a call that counts always holds. Plain
# substrings, far cheaper than a pattern over a whole line; `task`, `record` and `promote` are verbs,
# so they are looked for against the quote that closes them, escaped or not.
_MARKS = ("claim_acquire", "claim acquire", "worktree_acquire", "worktree_add", "worktree acquire",
          "worktree add", "specs task", "specs record", "specs promote", "pr_merge", "pr_record",
          "pr merge", "pr record",
          *(verb + quote for verb in ("task", "record", "promote") for quote in ('"', "'", '\\"')))


def _aimed_here(target: str | None, here: str | None, known: dict) -> bool:
    """Whether a call aimed at `target` is about the repository of `here`. No target is the
    session's own directory; one that cannot be read (a variable with no value) is doubt. A
    directory no longer on disk is judged by its nearest ancestor that is."""
    from quenching.session.worktrees import removed_slot, same_repository

    if target is None or here is None:
        return True
    if "$" in target:
        return False
    if (target, here) not in known:
        where = Path(os.path.expanduser(target))
        where = where if where.is_absolute() else Path(here) / where
        slot = removed_slot(where, here)
        while not where.exists() and where != where.parent:
            where = where.parent
        known[target, here] = slot or same_repository(where, here)
    return known[target, here]


def _shell_calls(command: str) -> list:
    """`(acts, id, target directory or None)` of the `cq` commands of one shell command."""
    if "cq" not in command or "<<" in command:      # a heredoc's lines are not commands
        return []
    values = {name: value.strip("\"'") for name, value in _SHELL_VAR.findall(command)}

    def read(text):
        return re.sub(r"\$\{?(\w+)\}?", lambda m: values.get(m[1], m[0]), text.strip("\"'"))

    found = []
    for acts, pattern in _SHELL:
        for match in pattern.finditer(command):
            moved = [m[1] for m in _CD.finditer(command, 0, match.end())]
            target = match["root"] or (moved[-1] if moved else None)
            found.append((acts, match["id"], None if target is None else read(target)))
    return found


def _arguments(code: str, start: int) -> str:
    """The top level of the object opened just before `start`: nested values are dropped and long
    text emptied, so only the call's own keys are read."""
    depth, kept, last = 1, [], start
    for lexeme in _LEXEME.finditer(code, start):
        token = lexeme[0]
        if depth == 1:
            kept.append(code[last:lexeme.start()])
        last = lexeme.end()
        if token in "{[(":
            depth += 1
        elif token in "}])":
            depth -= 1
            if not depth:
                break
        elif depth == 1:
            kept.append(token if _PLAIN.match(token) else '""')
    return "".join(kept)


def _script_value(body: str, code: str, name: str) -> str | None:
    """The text of argument `name`: a literal, or a constant the script assigns once."""
    if found := re.search(rf"\b{name}[\"']?\s*:\s*(?:([\"'`])(.*?)\1|(\d+)|([A-Za-z_]\w*))", body):
        if found[2] is not None or found[3]:
            return found[3] or found[2]
        variable = found[4]
    elif re.search(rf"(?:^|,)\s*{name}\s*(?:,|$)", body.strip()):
        variable = name
    else:
        return None
    given = set(re.findall(rf"\b{variable}\s*=\s*(?:[\"'`]([^\"'`\n]*)[\"'`]|(\d+)\b)", code))
    return "".join(given.pop()) if len(given) == 1 else f"${variable}"


def call_specs(name, args, here: str | None = None, known: dict | None = None) -> tuple[set, set]:
    """`(specs the call works, specs it merges or records)`: a direct `<pillar>_<class>` call, a Code
    Mode script or a `cq` command, aimed at the repository of `here`."""
    worked: set = set()
    acted: set = set()
    if not isinstance(args, dict):
        return worked, acted
    known = {} if known is None else known

    def take(acts, value, target):
        value = str(value or "").lstrip("#")
        if value.isdigit() and _aimed_here(target, here, known):
            (acted if acts else worked).add(value)

    bare = (name or "").rpartition("__")[2].removeprefix("quenching_").lower()
    call = (bare, args.get("verb"))
    if bare in _SHELL_TOOLS:
        if isinstance(command := args.get("command"), str):
            for found in _shell_calls(command):
                take(*found)
    elif key := _EVIDENCE.get(call) or _ACTS.get(call):
        if call == ("specs_write", "record") and not any(args.get(k) for k in _RECORD_WRITES):
            return worked, acted
        take(call in _ACTS, args.get(key), str(args["root"]) if args.get("root") else None)
    elif isinstance(code := args.get("code"), str):
        for start in _SCRIPT_CALL.finditer(code):
            tool = re.match(r"\w+", start[0])[0]
            body = _arguments(code, start.end())
            if not (verb := _VERB_ARG.search(body)):
                continue
            call = (tool, verb[1])
            if call == ("specs_write", "record") and not _RECORD_WRITE.search(body):
                continue
            if key := _EVIDENCE.get(call) or _ACTS.get(call):
                take(call in _ACTS, _script_value(body, code, key), _script_value(body, code, "root"))
    return worked, acted


def is_verifier(agent) -> bool:
    return isinstance(agent, str) and agent.rsplit(":", 1)[-1].removeprefix("quenching-") == VERIFIER


def decide(evidence: set, *signals: set) -> str | None:
    """The evidence, when there is any, else what the signals name."""
    return attribute(set(evidence)) if evidence else attribute(*signals)


def builder(own: str | None, others: set) -> str | None:
    """`own`, unless the session also merged, recorded or launched work for another spec."""
    return "" if own and others - {own} else own


def title_ids(title) -> set:
    found = TITLE_RE.match(title) if isinstance(title, str) else None
    return {found[1]} if found else set()


def request_ids(text) -> set:
    """What the first request declares: a `Spec:` line wins over the branches it merely mentions."""
    if not isinstance(text, str):
        return set()
    return set(DECLARED_RE.findall(text)) or set(BRANCHED_RE.findall(text))


def asked_for(title, request) -> str | None:
    """The spec a launched session was asked to work: its title or its `Spec:` line. A branch it
    ran on or a `plan/<id>` it was told about (to leave alone, say) is not one."""
    declared = set(DECLARED_RE.findall(request)) if isinstance(request, str) else set()
    return attribute(title_ids(title), declared)


def attribute(*signals: set) -> str | None:
    """The one spec the signals name; "" when they disagree, None when there is none."""
    found = set().union(*signals)
    if not found:
        return None
    return found.pop() if len(found) == 1 else ""


def inherit(own: dict, parents: dict) -> dict:
    """session -> spec ("" for none): a session with no signal of its own takes its parent's."""
    out = {}
    for sid in parents:
        seen, cur = set(), sid
        while cur in parents and cur not in seen and own.get(cur) is None:
            seen.add(cur)
            cur = parents[cur]
        out[sid] = own.get(cur) or ""
    return out


def _columns(db: sqlite3.Connection, table: str) -> set:
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}  # noqa: S608 — fixed names


def _opencode_calls(db: sqlite3.Connection, tables: set, homes: dict) -> tuple[dict, dict]:
    """`(session -> specs its calls work, session -> specs they merge or record)`; a call that
    errored counts for nothing. A row that is not JSON is passed over."""
    queries = []
    pick = ("json_extract({0}, '$.name'), json_extract({0}, '$.state.input'), "
            "json_extract({0}, '$.state.status')")
    if "session_part" in tables:
        data = "iif(json_valid(data), data, '{}')"
        queries.append(f"SELECT session_id, {pick.format(data)} FROM session_part "
                       "WHERE instr(data, '\"tool\"') "
                       f"AND json_extract({data}, '$.type') = 'tool'")
    if "session_message" in tables:
        data = "iif(json_valid(m.data), m.data, '{}')"
        queries.append(
            f"SELECT m.session_id, {pick.format('block.value')} FROM session_message AS m, "
            f"json_each(CASE WHEN json_type({data}, '$.content') = 'array' THEN "
            f"json_extract({data}, '$.content') ELSE '[]' END) AS block "
            "WHERE m.type = 'assistant' AND instr(m.data, '\"tool\"') "
            "AND json_extract(block.value, '$.type') = 'tool'")
    worked: dict = {}
    acted: dict = {}
    known: dict = {}
    for query in queries:
        for sid, name, raw, status in db.execute(query):    # noqa: S608 — fixed text
            if (status == "error" or not raw or sid not in homes
                    or not any(mark in raw for mark in _MARKS)):        # spares decoding
                continue
            try:
                args = json.loads(raw)
            except (ValueError, TypeError):
                continue
            ran, recorded = call_specs(name, args, homes[sid], known)
            if ran:
                worked.setdefault(sid, set()).update(ran)
            if recorded:
                acted.setdefault(sid, set()).update(recorded)
    return worked, acted


def opencode_specs(db: sqlite3.Connection, tables: set, parents: dict, root: Path | None = None) -> dict:
    """session id -> spec id of an OpenCode store; `parents` is session id -> parent id. A call is
    judged against `root`'s repository, else against the session's own directory."""
    titles: dict = {}
    homes: dict = dict.fromkeys(parents, os.fspath(root) if root else None)
    verifiers: set = set()
    for table in ("session", "session_v2"):
        if table not in tables:
            continue
        columns = _columns(db, table)
        if "title" in columns:
            titles.update(db.execute(f"SELECT id, title FROM {table}"))  # noqa: S608 — fixed names
        if "agent" in columns:
            verifiers.update(sid for sid, agent in db.execute(f"SELECT id, agent FROM {table}")  # noqa: S608
                             if is_verifier(agent))
        if not root and "directory" in columns:
            homes.update((sid, where) for sid, where in
                         db.execute(f"SELECT id, directory FROM {table}") if sid in homes)  # noqa: S608
    prompts: dict = {}
    if "session_message" in tables:
        query = ("SELECT session_id, iif(json_valid(data), json_extract(data, '$.text'), NULL) "
                 "FROM session_message WHERE type = 'user' ORDER BY session_id, seq")
        for sid, text in db.execute(query):
            prompts.setdefault(sid, text)
    worked, acted = _opencode_calls(db, tables, homes)
    named = {sid: decide(worked.get(sid, set()), title_ids(titles.get(sid)), request_ids(prompts.get(sid)))
             for sid in parents}
    others: dict = {sid: set(found) for sid, found in acted.items()}
    for sid in parents:
        # What a session was launched to work counts against every session above it.
        asked = asked_for(titles.get(sid), prompts.get(sid))
        launched = worked.get(sid) or ({asked} if asked else set())
        seen, cur = {sid}, parents[sid]
        while cur in parents and cur not in seen:
            others.setdefault(cur, set()).update(launched)
            seen.add(cur)
            cur = parents[cur]
    own = {sid: "" if sid in verifiers else builder(named[sid], others.get(sid, set())) for sid in parents}
    return inherit(own, parents)


def opencode_repository(db: sqlite3.Connection, tables: set, cwd: Path) -> set:
    """The ids of the sessions of `cwd`'s repository.

    A directory still on disk answers for itself; a removed worktree is recognised by the project id
    it shares with a session that does. A session outside any project follows its parent."""
    from quenching.session.worktrees import same_repository

    rows: dict = {}
    for table in ("session", "session_v2"):
        if table in tables:
            project = "project_id" if "project_id" in _columns(db, table) else "NULL"
            query = f"SELECT id, parent_id, directory, {project} FROM {table}"  # noqa: S608
            for sid, parent, directory, pid in db.execute(query):
                rows[sid] = (parent, directory, pid)
    here: dict = {}
    for _, directory, _ in rows.values():
        if directory not in here:
            here[directory] = bool(directory) and same_repository(directory, cwd)
    projects = {pid for _, directory, pid in rows.values()
                if here[directory] and pid not in _SHARED_PROJECTS}
    kept = set()
    for sid in rows:
        seen, cur = set(), sid
        while cur in rows and cur not in seen:
            seen.add(cur)
            parent, directory, pid = rows[cur]
            if here[directory] or pid in projects:
                kept.add(sid)
            elif pid in _SHARED_PROJECTS:
                cur = parent
                continue
            break
    return kept


def _claude_calls(line: str, calls: dict, failed: set, here: str | None, known: dict) -> None:
    try:
        content = json.loads(line)["message"]["content"]
    except (ValueError, KeyError, TypeError):
        return
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "tool_use":
            found = call_specs(block.get("name"), block.get("input"), here, known)
            if any(found):
                calls[block.get("id")] = found
        elif block.get("type") == "tool_result" and block.get("is_error"):
            failed.add(block.get("tool_use_id"))


# One run asks about a transcript several times: itself, its parent and the cost rows.
_READ: dict = {}


def _claude_signal(path: Path, root: str | None) -> tuple:
    """`(spec named or None, specs worked, specs merged or recorded, spec it was asked for)` of one
    transcript. The last is `asked_for`."""
    try:
        stat = path.stat()
    except OSError:
        return None, set(), set(), None
    key = (os.fspath(path), stat.st_mtime_ns, stat.st_size, root)
    if key not in _READ:
        _READ[key] = _read_signal(path, root)
    return _READ[key]


def _read_signal(path: Path, root: str | None) -> tuple:
    title = request = here = None
    branches: set = set()
    calls: dict = {}            # tool_use id -> (specs worked, specs merged or recorded)
    failed: set = set()
    known: dict = {}
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for n, line in enumerate(fh):
                if found := _BRANCH_FIELD.search(line):
                    name = found[1]
                    spec = branch_spec(name)
                    branches.update([spec] if spec else BRANCHED_RE.findall(name))
                if (calls and '"is_error"' in line) or (
                        '"tool_use"' in line and any(mark in line for mark in _MARKS)):
                    here = here or root or started_in(path)
                    _claude_calls(line, calls, failed, here, known)
                wanted = '"custom-title"' in line or (request is None and n < SPEC_SCAN)
                if not wanted:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                if rec.get("type") == "custom-title":
                    title = rec.get("customTitle")
                elif request is None and rec.get("type") == "user" and not rec.get("isMeta"):
                    msg = rec.get("message")
                    content = msg.get("content") if isinstance(msg, dict) else None
                    if isinstance(content, list):
                        content = " ".join(str(b.get("text") or "") for b in content
                                           if isinstance(b, dict) and b.get("type") == "text")
                    request = content if isinstance(content, str) and content.strip() else None
    except OSError:
        return None, set(), set(), None
    kept = [found for use, found in calls.items() if use not in failed]
    worked = set().union(*(ran for ran, _ in kept))
    named = decide(worked, title_ids(title), request_ids(request), branches)
    asked = asked_for(title, request)
    return named, worked, set().union(*(recorded for _, recorded in kept)), asked


def claude_spec(path: Path, root: Path | None = None) -> str:
    """The spec a Claude Code transcript worked on, a subagent's falling back to its session's."""
    where = os.fspath(root) if root else None
    named, _, others, _ = _claude_signal(path, where)
    others = set(others)
    session = session_folder(path)
    if session is None:
        for child in agent_files(path.with_suffix("") / "subagents"):
            _, child_worked, _, asked = _claude_signal(child, where)
            others |= child_worked or ({asked} if asked else set())
    if named is None and session is not None:
        return claude_spec(session.with_suffix(".jsonl"), root)
    return builder(named, others) or ""

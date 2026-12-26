"""`cache --inflow` — what entered the context, by origin, and how much of it was read again later.

A tool result enters the context once and is then re-read from the cache at every later request of
its session, so its weight is `tokens x requests left`. Only sizes (characters / 4, the estimate
`skillListing` uses), tool names, file paths and the `cq components read` target are taken from a
record; the content itself is never kept or printed. Claude Code reads `tool_use`/`tool_result`
blocks, OpenCode the tool entries of `session_message`."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from quenching.session.commands.cost import parse_instant

CQ_READ = re.compile(r"components\s+read\s+(?:--\S+\s+)*[\"']?([^\s\"']+)")
READ_TOOLS = {"read", "view"}
SHELL_TOOLS = {"bash", "shell", "powershell"}


def _tail(path: str) -> str:
    path = path.replace("\\", "/")
    for marker in ("/references/", "/skills/", "/standards/"):
        at = path.rfind(marker)
        if at >= 0:
            return path[at + 1:]
    return "/".join(path.split("/")[-2:])


def family(command: str) -> str:
    """The command a shell call ran, by its first real word: `cd x && git log | head` is `git`.

    Leading `cd`, env assignments and `sudo` are skipped, a path is cut to its basename and a
    `cq`-named launcher is `cq`, so `python3 .../bin/cq specs` stays apart from `python3 -m pytest`."""
    for part in re.split(r"&&|\|\||;|\|", command or ""):
        words = part.split()
        while words and (re.fullmatch(r"\w+=\S*", words[0]) or words[0] in ("sudo", "time", "env")):
            words.pop(0)
        if not words or words[0] in ("cd", "export", "set", "source", "."):
            continue
        first = words[0].replace("\\", "/").rsplit("/", 1)[-1]
        if first.startswith("python") and len(words) > 1:
            if words[1].replace("\\", "/").rsplit("/", 1)[-1] in ("cq", "cq.cmd"):
                return "cq"
            return first
        return first.removesuffix(".cmd").removesuffix(".exe") or "shell"
    return "shell"


def origin(name: str, args: object) -> tuple:
    """(kind, key) of a tool call: where its result came from."""
    args = args if isinstance(args, dict) else {}
    tool = (name or "unknown").lower()
    bridged = tool.rpartition("__")[2]      # `mcp__opencode__read` is the read tool behind a bridge
    if bridged in READ_TOOLS or bridged in SHELL_TOOLS:
        tool = bridged
    if tool in SHELL_TOOLS:
        match = CQ_READ.search(str(args.get("command") or ""))
        if match:
            part = "sections" if "--sections" in str(args.get("command")) else "whole"
            return f"cq-read-{part}", _tail(match[1])
        return "shell", f"shell:{family(str(args.get('command') or ''))}"
    path = args.get("path") or args.get("filePath") or args.get("file_path")
    if tool in READ_TOOLS and isinstance(path, str):
        norm = _tail(path)
        return ("reference" if "references/" in norm or "skills/" in norm else "code"), norm
    if tool.startswith("mcp") or tool in ("execute", "search"):
        return "mcp", tool
    return "tool", tool


def _size(content: object) -> int:
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(str(b.get("text") or "")) for b in content if isinstance(b, dict))
    return 0


class Tally:
    def __init__(self):
        self.rows: dict = {}
        self.counted: dict = {}     # result -> the transcript that counted it
        self.copied: dict = {}      # result -> (row, tokens) of one only seen as a copy so far

    def add(self, harness: str, calls: list, steps: int, agent: str = "main", ids: list | None = None,
            file: str = "") -> None:
        """`calls` are (origin, chars, step the result landed at); `steps` is the session's request count.

        `ids` runs parallel to a Claude transcript's `calls`: (result, or None with no tool id; the agent
        that made the request when another transcript did, else None). A result counts once across
        transcripts, for the agent that asked for it; every transcript adds what it re-read of it."""
        for n, ((kind, key), chars, at) in enumerate(calls):
            tokens = chars // 4
            result, maker = ids[n] if ids else (None, None)
            owner = maker or agent
            row = self.rows.setdefault((harness, kind, key, owner), {
                "harness": harness, "agent": owner, "kind": kind, "origin": key,
                "calls": 0, "tokens": 0, "reread": 0})
            row["reread"] += tokens * max(0, steps - at)
            if result is not None and maker:
                self.copied.setdefault(result, (row, tokens))
            elif result is None or self.counted.setdefault(result, file) == file:
                row["calls"] += 1
                row["tokens"] += tokens

    def close(self) -> None:
        """Count the results no maker's transcript holds: a session resumed before they arrived."""
        for result, (row, tokens) in self.copied.items():
            if result not in self.counted:
                row["calls"] += 1
                row["tokens"] += tokens
        self.copied = {}

    def top(self, limit: int) -> list:
        return sorted(self.rows.values(), key=lambda r: (-r["reread"], r["harness"], r["origin"], r["agent"]))[:limit]


def _compact(calls: list, at: int) -> None:
    """A compaction drops every result still in context: none of them is re-read past `at`."""
    for call in reversed(calls):
        if call[3] is not None:
            break
        call[3] = at


def _placed(calls: list, total: int, steps: int) -> list:
    """`[origin, chars, at, end]` as (origin, chars, position), where `steps - position` is the re-reads:
    the requests between the result and its compaction, else the last of `total`."""
    return [(origin, chars, steps - ((total if end is None else end) - at)) for origin, chars, at, end in calls]


def claude_file(path: Path, anomalies: list, since: datetime | None = None,
                makers: dict | None = None, ids: list | None = None) -> tuple:
    """(calls, steps) of one transcript; a request is a distinct `message.id`, and a compaction ends the
    re-reading of the results before it.

    Under `since`, a request is judged once, by its first record; an older one is no step and an older tool
    result is left out. What was re-read does not depend on it: positions count every request.

    `makers` maps a `message.id` to (transcript, agent) of the session that made it: a request another
    transcript made was copied here, so it is no step. `ids`, when given, gets `Tally.add`'s rows."""
    def counted(rec: dict, line: int, what: str) -> bool:
        if since is None:
            return True
        when = parse_instant(rec.get("timestamp"))
        if when is None:
            anomalies.append({"file": path.name, "line": line,
                              "message": f"{what} has no parsable timestamp, not counted under --since"})
            return False
        return when >= since

    name, makers = str(path), makers or {}
    seen: dict = {}     # id of a request made here -> whether it is in the window
    pending: dict = {}
    calls: list = []
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for n, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    anomalies.append({"file": path.name, "line": n, "message": "unparsable record"})
                    continue
                if isinstance(rec, dict) and rec.get("isCompactSummary"):
                    _compact(calls, len(seen))
                    continue
                msg = rec.get("message") if isinstance(rec, dict) else None
                content = msg.get("content") if isinstance(msg, dict) else None
                if not isinstance(content, list):
                    continue
                if rec.get("type") == "assistant":
                    mid = msg.get("id")
                    if isinstance(mid, (dict, list)):
                        mid = None
                    made = mid if isinstance(mid, str) else None     # what a copy can be told by
                    home, maker = makers.get(made, (name, None))
                    copied = home != name
                    request = mid or rec.get("requestId") or rec.get("uuid")
                    if not copied and request not in seen:
                        seen[request] = counted(rec, n, "request")
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "tool_use":
                            tool = block.get("id")
                            pending[tool] = (origin(block.get("name"), block.get("input")),
                                             (made, tool) if made and tool is not None else None,
                                             maker if copied else None)
                elif rec.get("type") == "user":
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "tool_result" \
                                and block.get("tool_use_id") in pending:
                            call, result, maker = pending.pop(block.get("tool_use_id"))
                            if counted(rec, n, "tool result"):
                                calls.append([call, _size(block.get("content")), len(seen), None])
                                if ids is not None:
                                    ids.append((result, maker))
    except OSError:
        pass
    steps = sum(seen.values())
    return _placed(calls, len(seen), steps), steps     # re-reads count every request of the file, in window or not


def opencode_calls(db: sqlite3.Connection, keep, since_ms: int | None, anomalies: list) -> dict:
    """session id -> (calls, steps) from the v2 `session_message` assistant rows `keep` accepts."""
    out: dict = {}
    query = ("SELECT session_id, type, data FROM session_message "
             "WHERE type IN ('assistant', 'compaction') ORDER BY session_id, seq")
    for sid, kind, raw in db.execute(query):
        if not keep(sid):
            continue
        if kind == "compaction":
            if sid in out:
                _compact(*out[sid])
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            anomalies.append({"file": "opencode", "line": 0, "message": f"unparsable message in {sid}"})
            continue
        created = (data.get("time") or {}).get("created") if isinstance(data, dict) else None
        if since_ms is not None and not (isinstance(created, (int, float)) and created >= since_ms):
            continue
        calls, steps = out.setdefault(sid, ([], 0))
        steps += 1
        for block in (data.get("content") if isinstance(data.get("content"), list) else []):
            state = block.get("state") if isinstance(block, dict) else None
            if isinstance(state, dict) and block.get("type") == "tool":
                calls.append([origin(block.get("name"), state.get("input")), _size(state.get("content")), steps,
                              None])
        out[sid] = (calls, steps)
    return {sid: (_placed(calls, steps, steps), steps) for sid, (calls, steps) in out.items()}

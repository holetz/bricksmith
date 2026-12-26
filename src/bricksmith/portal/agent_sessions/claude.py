"""Claude Code sessions: transcripts in ``<home>/projects/<encoded directory>/`` and live files in ``sessions/``."""

from __future__ import annotations

import json
import os
import re
import shlex
import threading
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.portal.agent_sessions.model import Scan, Session, spec_of
from bricksmith.portal.agent_sessions.scan import under

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from typing import BinaryIO

DEFAULT_HOME = Path.home() / ".claude"


def encode(path: Path) -> str:
    """Return the directory name Claude Code gives a working directory (non-alphanumerics become dashes)."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def _real(cwd: object) -> str:
    """Return a written working folder with links and ``..`` resolved, or an empty string when it is not one."""
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return ""
    try:
        return os.path.realpath(cwd)
    except (OSError, ValueError):
        return ""


def _epoch(stamp: object) -> float:
    if not isinstance(stamp, str):
        return 0.0
    try:
        return datetime.fromisoformat(stamp).timestamp()
    except ValueError:
        return 0.0


def _alive(pid: object) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


#: The counts of a reply that are in the context once it ends: the request (cached or not) and the answer.
_USAGE = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
#: Why a session has no context figure.
NO_REPLY = "no reply with token counts yet"
COMPACTED = "compacted since the last reply"
UNREADABLE = "a later line could not be read"


def _used(usage: dict[str, Any]) -> int:
    return sum(_int(usage.get(f)) for f in _USAGE)


def _in_context(usage: dict[str, Any]) -> int:
    """Return the tokens of the reply's last request: the top-level counts of a reply made of several may be zero."""
    steps = usage.get("iterations")
    messages = (
        [s for s in steps if isinstance(s, dict) and s.get("type") == "message"] if isinstance(steps, list) else []
    )
    return _used(messages[-1] if messages else usage)


#: How many transcripts have what was found in them kept in memory, and the bytes compared before reading on.
CACHE_ENTRIES = 10_000
_GUARD = 4096
_BLOCK = 65536


def _placed(cwd: str, roots: Sequence[Path], *, below: bool) -> str:
    """Return the folder a session is in when it is inside a root, else an empty string.

    A transcript of the root's own folder that names none is of the root; one from below is resolved and has no default.
    """
    directory = _real(cwd) if below else cwd or str(roots[0])
    return directory if directory and under(directory, roots) else ""


def _record(line: bytes) -> object:
    return json.loads(line.decode("utf-8", errors="replace"))


@dataclass
class _Facts:
    """What the lines of a transcript say, folded in order."""

    cwd: str = ""
    branch: str = ""
    title: str = ""
    cost: float | None = None
    last: float = 0.0
    context: int | None = None
    context_gap: str = NO_REPLY
    tokens: int = 0
    broken: int = 0
    cut: bool = False  # a line that could not be read follows the last working folder named
    seen: set[str] = field(default_factory=set)
    agents: set[str] = field(default_factory=set)

    def copy(self) -> _Facts:
        return _Facts(**{**vars(self), "seen": set(self.seen), "agents": set(self.agents)})

    def fold(self, line: bytes) -> None:
        try:
            record = _record(line)
        except ValueError:
            self.broken += 1
            self.cut = True
            self.context, self.context_gap = None, UNREADABLE
            return
        if isinstance(record, dict):
            self._note(record)
            self._context(record)

    def _note(self, record: dict[str, Any]) -> None:
        kind = record.get("type")
        if isinstance(record.get("cwd"), str):
            self.cwd, self.cut = record["cwd"], False
        if isinstance(record.get("gitBranch"), str) and record["gitBranch"]:
            self.branch = record["gitBranch"]
        self.last = max(self.last, _epoch(record.get("timestamp")))
        if record.get("isSidechain") is True:
            self.agents.add(str(record.get("agentId") or record.get("sessionId") or ""))
        if kind == "ai-title" and isinstance(record.get("aiTitle"), str):
            self.title = record["aiTitle"]
        elif kind == "cost-state" and isinstance(record.get("totalCostUSD"), int | float):
            self.cost = float(record["totalCostUSD"])
        elif kind == "assistant" and isinstance(record.get("message"), dict):
            message = record["message"]
            usage = message.get("usage")
            key = message.get("id")
            if isinstance(usage, dict) and key not in self.seen:
                self.seen.add(key)
                self.tokens += _used(usage)

    def _context(self, record: dict[str, Any]) -> None:
        """Keep the context the main thread's latest record leaves; a subagent's records have a context of their own."""
        if record.get("isSidechain") is True:
            return
        if record.get("subtype") == "compact_boundary" or record.get("isCompactSummary") is True:
            self.context, self.context_gap = None, COMPACTED
            return
        message = record.get("message")
        if record.get("type") != "assistant" or not isinstance(message, dict):
            return
        if isinstance(message.get("usage"), dict):
            tokens = _in_context(message["usage"])
            if tokens:  # a reply Claude Code writes itself (an interrupt, an API error) counts nothing
                self.context, self.context_gap = tokens, ""


@dataclass(frozen=True)
class _Entry:
    """What one reading of a transcript found, and the file it was read from (``stamp``); never changed once kept.

    ``first`` and ``last`` are the first and the last working folder named. ``facts`` is all the file says, and is
    ``None`` for a transcript left out without being read whole. ``done`` is what its complete lines say, ``offset``
    where they end and ``head`` and ``tail`` the bytes around that, to read on from there.
    """

    stamp: tuple[int, int, int, int, int]  # device, inode, size, time of the content, time of the file
    first: str | None
    last: str = ""
    broken: bool = False  # a line before the first working folder could not be read
    cut: bool = False  # and one after the last
    facts: _Facts | None = None
    done: _Facts | None = None
    offset: int = 0
    head: bytes = b""
    tail: bytes = b""


class _Cache:
    """The entries by path, bounded, in the order last used. Nothing of it is written to disk."""

    def __init__(self) -> None:
        self.entries: OrderedDict[str, tuple[int, _Entry]] = OrderedDict()
        self.reading = 0
        #: One reading at a time: a second caller then finds what the first one read.
        self.lock = threading.Lock()

    def get(self, path: str) -> _Entry | None:
        kept = self.entries.get(path)
        return kept[1] if kept else None

    def put(self, path: str, entry: _Entry) -> None:
        """Keep the entry; when full, drop the oldest one unless this reading used it.

        Readings go over the files in one order, so dropping one still in use would leave nothing to find next time.
        """
        if path not in self.entries and len(self.entries) >= CACHE_ENTRIES:
            oldest = next(iter(self.entries))
            if self.entries[oldest][0] == self.reading:
                return
            del self.entries[oldest]
        self.entries[path] = (self.reading, entry)
        self.entries.move_to_end(path)


_CACHE = _Cache()


def _first_folder(handle: BinaryIO) -> tuple[str | None, bool]:
    """Return the first working folder the transcript names, and whether a line before it could not be read."""
    broken = False
    for line in handle:
        try:
            record = _record(line)
        except ValueError:
            broken = True
            continue
        cwd = record.get("cwd") if isinstance(record, dict) else None
        if _real(cwd):
            return str(cwd), broken
    return None, broken


def _backwards(handle: BinaryIO) -> Iterator[bytes]:
    """Yield the file's lines from the last to the first, reading it in blocks from its end."""
    end = handle.seek(0, os.SEEK_END)
    held: list[bytes] = []  # the pieces of a line that started before the blocks read so far
    while end:
        size = min(_BLOCK, end)
        end -= size
        handle.seek(end)
        pieces = handle.read(size).split(b"\n")
        if len(pieces) == 1:
            held.append(pieces[0])
            continue
        yield pieces[-1] + b"".join(reversed(held))
        yield from reversed(pieces[1:-1])
        held = [pieces[0]]
    yield b"".join(reversed(held))


def _last_folder(handle: BinaryIO) -> tuple[str, bool]:
    """Return the last working folder the transcript names, and whether a line after it could not be read."""
    cut = False
    for number, line in enumerate(_backwards(handle)):
        if not number and not line:
            continue  # what follows the last newline is no line
        try:
            record = _record(line)
        except ValueError:
            cut = True
            continue
        if isinstance(record, dict) and isinstance(record.get("cwd"), str):
            return record["cwd"], cut
    return "", cut


def _grew(handle: BinaryIO, stamp: tuple[int, int, int, int, int], old: _Entry) -> bool:
    """Return whether the file is the one read, longer, with the same bytes at its start and where reading stopped."""
    if old.done is None or old.stamp[:2] != stamp[:2] or stamp[2] <= old.stamp[2]:
        return False
    handle.seek(0)
    if handle.read(len(old.head)) != old.head:
        return False
    handle.seek(old.offset - len(old.tail))
    return handle.read(len(old.tail)) == old.tail


def _whole(handle: BinaryIO, stamp: tuple[int, int, int, int, int], old: _Entry | None) -> _Entry:
    """Read the transcript to its end, on from where ``old`` stopped when one is given."""
    done = old.done.copy() if old is not None and old.done is not None else _Facts()
    offset = old.offset if old is not None else 0
    handle.seek(offset)
    rest = b""
    for line in handle:
        if not line.endswith(b"\n"):
            rest = line  # still being written: it counts now and is read again once the file grows
            break
        done.fold(line)
        offset += len(line)
    facts = done
    if rest:
        facts = done.copy()
        facts.fold(rest)
    handle.seek(0)
    head = handle.read(min(_GUARD, offset))
    handle.seek(max(0, offset - _GUARD))
    tail = handle.read(offset - max(0, offset - _GUARD))
    return _Entry(stamp, None, facts.cwd, cut=facts.cut, facts=facts, done=done, offset=offset, head=head, tail=tail)


def _listed(first: str | None, last: str, roots: Sequence[Path], *, below: bool) -> bool:
    """Return whether the transcript is one of the project's sessions, so all of it is needed.

    It ends inside a root; from below a root it starts inside one too. One of a root's own folder that names no working
    folder is of that root.
    """
    if first is None:
        return not below
    return bool(_placed(last, roots, below=below)) and (not below or bool(_placed(first, roots, below=True)))


def _unproven(entry: _Entry, roots: Sequence[Path], *, below: bool) -> bool:
    """Return whether a line that could not be read may be what puts a transcript that is not listed in a root.

    It may be the last folder named when it follows the last one read; from below a root, the first one too when it
    precedes the first one read. So it is not proved to be of another folder.
    """
    ends_inside = bool(_placed(entry.last, roots, below=below))
    starts_inside = not below or bool(_placed(entry.first or "", roots, below=True))
    if ends_inside and starts_inside:
        return False
    return (ends_inside or entry.cut) and (starts_inside or entry.broken)


def _look(file: Path, roots: Sequence[Path], *, below: bool) -> _Entry:
    """Return where the transcript ran and, when it is one of the project's sessions, all it says.

    An unchanged file is not opened. One that is left out is read no further than its first and last working folders.
    A failure raises ``OSError`` and keeps nothing.
    """
    stat = file.stat()
    stamp = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    key = str(file)
    old = _CACHE.get(key)
    if old is not None and old.stamp == stamp and (old.facts or not _listed(old.first, old.last, roots, below=below)):
        _CACHE.put(key, old)
        return old
    with file.open("rb") as handle:
        if old is not None and _grew(handle, stamp, old):
            first, broken = old.first, old.broken
            if first is None:  # none was named yet: what was appended may name it
                handle.seek(0)
                first, broken = _first_folder(handle)
            entry = replace(_whole(handle, stamp, old), first=first, broken=broken)
        else:
            handle.seek(0)
            first, broken = _first_folder(handle)
            last, cut = _last_folder(handle) if first is not None else ("", False)
            if _listed(first, last, roots, below=below):
                entry = replace(_whole(handle, stamp, None), first=first, broken=broken)
            else:
                entry = _Entry(stamp, first, last, broken, cut)
    _CACHE.put(key, entry)
    return entry


class Claude:
    """Read-only adapter over a Claude Code home directory."""

    name = "claude"

    def __init__(self, home: Path | None = None) -> None:
        """Keep the home directory (``~/.claude`` by default)."""
        self.home = home or DEFAULT_HOME

    def exists(self) -> bool:
        """Return whether the home has a ``projects`` directory."""
        return (self.home / "projects").is_dir()

    def _files(self, folder: Path, suffix: str, result: Scan) -> list[Path]:
        """Return the folder's files by name; one that is not there has none, one that cannot be listed is unread."""
        try:
            return sorted(f for f in folder.iterdir() if f.suffix == suffix)
        except (FileNotFoundError, NotADirectoryError):
            return []
        except OSError as error:
            result.failed(self.name, error)
            return []

    def _live(self, result: Scan) -> dict[str, str]:
        """Return the live sessions' ids with their status, for processes still running."""
        live: dict[str, str] = {}
        for file in self._files(self.home / "sessions", ".json", result):
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                result.skipped += 1  # a session it names would read as ended
                continue
            if isinstance(data, dict) and isinstance(data.get("sessionId"), str) and _alive(data.get("pid")):
                live[data["sessionId"]] = str(data.get("status", ""))
        return live

    def _below(self, names: Sequence[str], result: Scan) -> list[Path]:
        """Return the transcript directories whose name may be that of a folder inside a root, roots' own excluded.

        The encoding loses information: the directory of a neighbour (``proj-x`` beside ``proj``) looks the same, so a
        name alone never places a session.
        """
        prefixes = tuple(f"{name}-" for name in names)
        try:
            return sorted(
                f for f in (self.home / "projects").iterdir() if f.name.startswith(prefixes) and f.name not in names
            )
        except (FileNotFoundError, NotADirectoryError):
            return []
        except OSError as error:
            result.failed(self.name, error)
            return []

    def read(self, roots: Sequence[Path]) -> Scan:
        """Return the sessions that ran in a root or in a folder inside one, each once.

        A transcript filed under the project, or one that only starts or only ends in it, and that is not listed is
        counted as of another folder; as skipped when a line that could not be read may be what puts it in a root.
        """
        with _CACHE.lock:
            _CACHE.reading += 1
            return self._read(roots)

    def _read(self, roots: Sequence[Path]) -> Scan:
        result = Scan()
        live = self._live(result)
        names = list(dict.fromkeys(encode(root) for root in roots))
        files = [
            (file, False) for name in names for file in self._files(self.home / "projects" / name, ".jsonl", result)
        ]
        files += [
            (file, True) for folder in self._below(names, result) for file in self._files(folder, ".jsonl", result)
        ]
        found, other = [], set()
        for file, below in files:
            try:
                entry = _look(file, roots, below=below)
                if below and entry.first is None:
                    # nothing says it is of this project, so nothing of it is kept
                    result.skipped += entry.broken
                    result.unplaced += not entry.broken
                else:
                    session = None
                    if _listed(entry.first, entry.last, roots, below=below):
                        session = self._session(file, entry, roots, live, below=below)
                    if session is not None and entry.facts is not None:
                        result.skipped += entry.facts.broken
                        found.append(session)
                    elif _unproven(entry, roots, below=below):
                        result.skipped += 1
                    elif not below or any(_placed(f, roots, below=True) for f in (entry.first or "", entry.last)):
                        other.add(file.stem)
            except OSError:
                result.skipped += 1
        once: dict[str, Session] = {}
        for session in sorted(found, key=lambda s: s.last_activity):
            once[session.id] = session
        result.sessions = list(once.values())
        result.elsewhere = len(other - once.keys())
        return result

    def _session(
        self, file: Path, entry: _Entry, roots: Sequence[Path], live: dict[str, str], *, below: bool
    ) -> Session | None:
        facts = entry.facts
        directory = _placed(facts.cwd, roots, below=below) if facts else ""
        if facts is None or not directory:
            return None
        sid = file.stem
        subdir = file.parent / sid / "subagents"
        count = len(facts.agents) or (len(list(subdir.glob("*.jsonl"))) if subdir.is_dir() else 0)
        status = live.get(sid)
        state = "ended" if status is None else ("active" if status == "busy" else "idle")
        last = facts.last or entry.stamp[3] / 1e9
        return Session(
            harness="claude", id=sid, title=facts.title or sid[:8], directory=directory, branch=facts.branch,
            state=state, last_activity=last, subagents=count, tokens=facts.tokens or None, cost=facts.cost,
            resume=f"cd {shlex.quote(directory)} && claude --resume {shlex.quote(sid)}", spec=spec_of(facts.branch),
            context=facts.context, context_gap=facts.context_gap,
        )  # fmt: skip

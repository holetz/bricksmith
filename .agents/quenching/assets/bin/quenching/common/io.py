"""Reading and writing a whole document — the atomic replace every writer goes
through, and the read that treats an unreadable file as absence.

Also the configuration's JSON read, which keeps what `json.loads` drops without a word: a key
declared twice in one object. The last declaration still wins, so a reader behaves as before; the
full path of every repeated key comes back beside the document, for the reader to refuse or warn
about.

Moved verbatim out of the pre-refactor specs script."""
from __future__ import annotations

import difflib
import json
import os
import pathlib
import re
import tempfile

from quenching.common.output import printable


def read_text(path: str) -> str | None:
    try:
        return pathlib.Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def keep_eol(path: str | pathlib.Path, text: str) -> str:
    """`text` (LF) with the line endings the file at `path` has now; write it with `newline=""`.

    An unchanged line keeps its own ending and a new one takes the predominant one, so an edit of
    one line is a diff of one line. Only endings differ from `text`, never its content."""
    try:
        raw = pathlib.Path(path).read_bytes().decode("utf-8")
    except OSError:
        return text
    if "\r\n" not in raw:
        return text
    if not re.search(r"(?<!\r)\n", raw):
        return text.replace("\n", "\r\n")
    from quenching.deploy.keep import eol_of   # local: the deploy package imports this module
    old, new = raw.split("\n"), text.split("\n")
    ends = [eol_of(raw)] * (len(new) - 1) + [""]
    matcher = difflib.SequenceMatcher(None, [line.removesuffix("\r") for line in old], new,
                                      autojunk=False)
    for start, at, size in matcher.get_matching_blocks():
        for step in range(size):
            if start + step < len(old) - 1 and at + step < len(new) - 1:
                ends[at + step] = "\r\n" if old[start + step].endswith("\r") else "\n"
    return "".join(line + end for line, end in zip(new, ends))


def write_text(path: str, text: str) -> None:
    """Replace a file's whole content ATOMICALLY — a reader never sees half a spec.

    Write-then-rename rather than `Path.write_text`, which truncates first: a reader landing in
    the window between the truncate and the write gets an empty or torn document. That window
    is why this is here rather than left alone — callers may read while a writer runs, and a
    write is never observable half-done. `os.replace` is atomic on POSIX and on Windows.

    The temp file is created in the SAME directory, so the rename never crosses a filesystem.
    `mkstemp` gives each writer its own name even where no lock covers them (a workspace still in
    the code tree has no worktree and takes no lock)."""
    p = pathlib.Path(path)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{p.name}.tmp-", dir=str(p.parent))
    owned_fd: int | None = fd
    try:
        # `newline=""`: the text lands as given; text mode on Windows would turn every `\n`
        # into `\r\n` and a `\r\n` into `\r\r\n`.
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            owned_fd = None
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, p)
    finally:
        if owned_fd is not None:
            os.close(owned_fd)
        try:
            os.unlink(tmp_name)      # a no-op after a successful replace; cleanup after a failure
        except OSError:
            pass


class _Pairs(list):
    """One object as read, so a list of the document is never mistaken for an object."""


def loads_noting_duplicates(text: str) -> tuple[object, list[str]]:
    """`(document, duplicates)`: what `json.loads(text)` returns, and each repeated key as a full
    path (`shared.dispatch`, `shared.dispatch.bodies[1].path`), its control characters escaped.
    Raises `json.JSONDecodeError` for every document the parser cannot read: one nested too deeply
    or holding an integer past the interpreter's digit limit included."""
    try:
        raw = json.loads(text, object_pairs_hook=_Pairs)
    except json.JSONDecodeError:
        raise
    except RecursionError as exc:
        raise json.JSONDecodeError("nested too deeply to be read", text, 0) from exc
    except ValueError as exc:
        raise json.JSONDecodeError(str(exc), text, 0) from exc
    found: dict[str, None] = {}
    holder: list = [None]
    # a stack, not recursion: the parser reads deeper than Python's recursion limit
    pending = [(raw, None, holder, 0, False)]   # (node, link, container, slot, repeated)
    while pending:
        node, link, into, slot, repeated = pending.pop()
        if repeated:
            found[_path(link)] = None
        children = []
        if isinstance(node, _Pairs):
            built = dict.fromkeys(key for key, _ in node)
            seen = set()
            for key, value in node:
                children.append((value, (link, key), built, key, key in seen))
                seen.add(key)
        elif isinstance(node, list):
            built = [None] * len(node)
            children = [(value, (link, index), built, index, False)
                        for index, value in enumerate(node)]
        else:
            built = node
        into[slot] = built
        pending.extend(reversed(children))
    return holder[0], list(found)


def _path(link) -> str:
    """The `(parent, step)` chain of one node as text: a key after a dot, an index in brackets."""
    steps = []
    while link:
        link, step = link
        steps.append(f"[{step}]" if isinstance(step, int) else f".{printable(step)}")
    return "".join(reversed(steps)).removeprefix(".")


def duplicate_keys_message(name: str, keys: list[str]) -> str:
    return (f"{name} declares a key more than once, and only the last declaration is read: "
            f"{', '.join(keys)}")

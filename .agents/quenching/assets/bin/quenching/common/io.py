"""Reading and writing a whole document — the atomic replace every writer goes
through, and the read that treats an unreadable file as absence.

Moved verbatim out of the pre-refactor specs script."""
from __future__ import annotations

import difflib
import os
import pathlib
import re
import tempfile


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

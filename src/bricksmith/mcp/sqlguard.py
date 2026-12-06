"""The read-only statement guard of the MCP ``query`` tool.

A statement is accepted only when, outside comments, quoted literals and quoted identifiers, it is one statement that
starts with ``SELECT`` or ``WITH`` and names no write, DDL, permission or session keyword. The accepted text runs
wrapped as ``SELECT * FROM (<query>) AS q LIMIT <n>``, so it must also be a query expression. This is the first layer;
the profile's read-only grants are the second.
"""

from __future__ import annotations

import re

from bricksmith.errors import ValidationError

#: Keywords refused anywhere outside literals: data changes, DDL, permissions, maintenance and session state.
REFUSED = frozenset({
    "ALTER", "ANALYZE", "CACHE", "CALL", "COMMENT", "COPY", "CREATE", "DELETE", "DROP", "EXECUTE", "GRANT",
    "INSERT", "LOAD", "MERGE", "MSCK", "OPTIMIZE", "PUT", "REFRESH", "REMOVE", "REPAIR", "RESTORE", "REVOKE",
    "SET", "TRUNCATE", "UNCACHE", "UPDATE", "USE", "VACUUM",
})  # fmt: skip
STARTS = ("SELECT", "WITH")
MAX_ROWS = 1000
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CLOSERS = {"'": "'", '"': '"', "`": "`"}


def _refuse(reason: str) -> ValidationError:
    return ValidationError(f"query refused: {reason}; only one read-only SELECT or WITH statement is accepted")


def skeleton(text: str) -> str:
    """Return ``text`` with comments, string literals and quoted identifiers blanked (same length, newlines kept)."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        char = text[i]
        if text.startswith("--", i):
            end = text.find("\n", i)
            end = n if end < 0 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                reason = "an unterminated block comment"
                raise _refuse(reason)
            end += 2
        elif char in _CLOSERS:
            end = i + 1
            while end < n and text[end] != _CLOSERS[char]:
                end += 2 if text[end] == "\\" and char != "`" else 1
            if end >= n:
                reason = "an unterminated quoted text"
                raise _refuse(reason)
            end += 1
        else:
            out.append(char)
            i += 1
            continue
        out.append("".join("\n" if c == "\n" else " " for c in text[i:end]))
        i = end
    return "".join(out)


def guard_select(text: str) -> str:
    """Return the statement to run (one trailing ``;`` dropped) or raise :class:`ValidationError` naming the reason."""
    blank = skeleton(text)
    stripped = blank.rstrip()
    if stripped.endswith(";"):
        cut = len(stripped) - 1
        text, blank = text[:cut], blank[:cut]
    if ";" in blank:
        reason = "more than one statement"
        raise _refuse(reason)
    words = [w.upper() for w in _WORD.findall(blank)]
    if not words:
        reason = "an empty statement"
        raise _refuse(reason)
    if words[0] not in STARTS:
        reason = f"it starts with {words[0]}"
        raise _refuse(reason)
    found = sorted(set(words) & REFUSED)
    if found:
        reason = f"it names {', '.join(found)} (backquote a column of that name)"
        raise _refuse(reason)
    return text.strip()


def wrap(query: str, limit: int) -> str:
    """Return ``query`` wrapped with a row cap; ``limit`` must be 1..MAX_ROWS."""
    if not 1 <= limit <= MAX_ROWS:
        msg = f"limit must be between 1 and {MAX_ROWS}"
        raise ValidationError(msg)
    return f"SELECT * FROM (\n{query}\n) AS q LIMIT {limit}"  # noqa: S608 - the query passed guard_select


__all__ = ["MAX_ROWS", "REFUSED", "guard_select", "skeleton", "wrap"]

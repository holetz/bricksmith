"""The read-only statement guard of the MCP ``query`` tool.

The guard accepts a fail-closed subset of SQL instead of mirroring the Spark lexer. A text that contains a comment
marker (``--``, ``/*``, ``*/``), a backslash, ``$$`` or a control character other than tab, CR and LF is refused before
any reading, inside literals too. On what remains every string literal, raw literal and quoted identifier ends at its
next matching quote, so the warehouse and this guard split the text the same way. The text is then accepted only when,
outside quotes, it is one statement that starts with ``SELECT`` or ``WITH`` and names no write, DDL, permission or
session keyword. The accepted text runs wrapped as ``SELECT * FROM (<query>) AS q LIMIT <n>``, so it must also be a
query expression. This is a first layer; the security boundary is the read-only identity of the server's profile.
"""

from __future__ import annotations

import re
import unicodedata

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
_QUOTES = "'\"`"


def _refuse(reason: str) -> ValidationError:
    return ValidationError(f"query refused: {reason}; only one read-only SELECT or WITH statement is accepted")


def line_comment_end(text: str, start: int) -> int | None:
    r"""Return where the line comment at ``start`` ends per the Spark lexer, or ``None`` when another reading disagrees.

    ``SIMPLE_COMMENT: '--' ('\\\n' | ~[\r\n])* '\r'? '\n'?``: the comment ends at ``\r`` or ``\n`` and continues over a
    backslash-newline. The end read before (the first ``\n``) is the other reading: where the two differ, other than by
    a ``\r\n`` pair, the warehouse and a reader could disagree on what is code, so the caller refuses.
    """
    at, n = start + 2, len(text)
    while at < n and text[at] not in "\r\n":
        at += 2 if text.startswith("\\\n", at) else 1
    newline = text.find("\n", start)
    before = n if newline < 0 else newline
    return at if before == at or (before == at + 1 and text[at] == "\r") else None


def block_comment_close(text: str, start: int) -> int | None:
    """Return where the block comment opening at ``start`` ends per the Spark lexer, or ``None`` when unterminated.

    ``BRACKETED_COMMENT: '/*' {!isHint()}? ( BRACKETED_COMMENT | . )*? '*/'`` (SqlBaseLexer.g4): inside the comment a
    ``/*`` opens a nested level only when not followed by ``+`` (the nested rule's predicate fails there, so ``.`` takes
    the ``/``); a ``*/`` closes one level. ``/*/`` opens and does not close (the ``*`` is spent on the opening).
    The opening itself is not checked: a top-level ``/*+`` is ``HENT_START``, code to Spark. Used by the slice scope
    lexer; :func:`guard_select` refuses every comment before reading.
    """
    depth, at, n = 1, start + 2, len(text)
    while at < n:
        if text.startswith("/*", at) and not text.startswith("/*+", at):
            depth += 1
            at += 2
        elif text.startswith("*/", at):
            depth -= 1
            at += 2
            if depth == 0:
                return at
        else:
            at += 1
    return None


#: Constructs refused anywhere in the text, with what to name and how to rewrite it.
_FORBIDDEN = (
    ("--", "a SQL comment (--)", "remove comments"),
    ("/*", "a SQL comment (/*)", "remove comments"),
    ("*/", "a comment close (*/)", "remove comments"),
    ("\\", "a backslash", "write it as chr(92) or drop the escape"),
    ("$$", "a $$ quoted body", "use a quoted string literal"),
)


def _precheck(text: str) -> None:
    """Refuse a text outside the accepted subset, before any lexing, wherever the construct appears."""
    for marker, name, remedy in _FORBIDDEN:
        if marker in text:
            reason = f"it contains {name}; {remedy}"
            raise _refuse(reason)
    for char in text:
        if char not in "\t\r\n" and unicodedata.category(char) == "Cc":
            reason = f"it contains the control character U+{ord(char):04X}; remove it"
            raise _refuse(reason)


def skeleton(text: str) -> str:
    """Return ``text`` with string literals and quoted identifiers blanked (same length, newlines kept).

    The text must already be inside the accepted subset (see :func:`guard_select`): with no comment and no backslash,
    each ``'..'``, ``".."`` and backquoted run ends at its next matching quote for every reader.
    """
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        quote = text[i]
        if quote not in _QUOTES:
            out.append(quote)
            i += 1
            continue
        end = text.find(quote, i + 1)
        if end < 0:
            reason = "an unterminated quoted text"
            raise _refuse(reason)
        end += 1
        out.append("".join("\n" if c == "\n" else " " for c in text[i:end]))
        i = end
    return "".join(out)


def guard_select(text: str) -> str:
    """Return the statement to run (one trailing ``;`` dropped) or raise :class:`ValidationError` naming the reason."""
    _precheck(text)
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


__all__ = [
    "MAX_ROWS",
    "REFUSED",
    "block_comment_close",
    "guard_select",
    "line_comment_end",
    "skeleton",
    "wrap",
]

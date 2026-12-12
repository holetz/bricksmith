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
    The opening itself is not checked: a top-level ``/*+`` is ``HENT_START``, code to Spark (see
    :func:`block_comment_end`).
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


def block_comment_end(text: str, start: int) -> int:
    """Return where the block comment at ``start`` ends; refuse a hint comment and an unterminated one.

    A top-level ``/*+`` is ``HENT_START`` to Spark, code and not a comment, so it is refused instead of modelled.
    The rest follows :func:`block_comment_close`.
    """
    if text.startswith("/*+", start):
        reason = "a hint comment"
        raise _refuse(reason)
    end = block_comment_close(text, start)
    if end is None:
        reason = "an unterminated block comment"
        raise _refuse(reason)
    return end


def _raw_prefix_at(text: str, i: int) -> bool:
    """Return whether ``text[i]`` is a standalone ``r``/``R`` directly before a single or double quote."""
    if text[i] not in "rR" or i + 1 >= len(text) or text[i + 1] not in "'\"":
        return False
    return i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")


def skeleton(text: str) -> str:
    r"""Return ``text`` with comments, string literals and quoted identifiers blanked (same length, newlines kept).

    Read per SqlBaseLexer.g4: ``SIMPLE_COMMENT`` and ``BRACKETED_COMMENT`` (see :func:`line_comment_end` and
    :func:`block_comment_close`; a line comment another reading ends elsewhere is refused), ``STRING_LITERAL`` and
    ``DOUBLEQUOTED_STRING`` (a backslash escapes any one character), raw ``R'..'`` / ``R".."`` (no escapes) and
    ``BACKQUOTED_IDENTIFIER`` (a doubled backquote reads as two adjacent identifiers).
    """
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        char = text[i]
        if text.startswith("--", i):
            end = line_comment_end(text, i)
            if end is None:
                reason = "a line comment read two ways"
                raise _refuse(reason)
        elif text.startswith("/*", i):
            end = block_comment_end(text, i)
        elif text.startswith("*/", i):
            # Spark lexes a top-level ``*/`` as HENT_END by longest match, so a ``/*`` that shares its ``/`` is read
            # differently by the guard and the lexer. Refused outright rather than modelling more of the lexer.
            reason = "a */ outside a comment"
            raise _refuse(reason)
        elif char in _CLOSERS or _raw_prefix_at(text, i):
            # A Spark raw literal (r'...' / R"...") has no escapes: it ends at the next matching quote.
            raw = char in "rR"
            quote_at = i + 1 if raw else i
            quote = text[quote_at]
            end = quote_at + 1
            while end < n and text[end] != _CLOSERS[quote]:
                end += 2 if text[end] == "\\" and quote != "`" and not raw else 1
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


__all__ = [
    "MAX_ROWS",
    "REFUSED",
    "block_comment_close",
    "block_comment_end",
    "guard_select",
    "line_comment_end",
    "skeleton",
    "wrap",
]

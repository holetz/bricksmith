"""Short, readable reasons for a panel that is ``unknown`` because a statement or a call failed.

A workspace error is often several lines long (a SQL state, a position marker, a stack of causes). The panels show one
line; the full text stays in the log and the audit trail.
"""

from __future__ import annotations

import re

#: The longest reason, in characters, once a message is cut to its first line.
MAX_REASON = 160

#: The command that writes the tables of a panel, by panel id (offered in the reason when its tables are missing).
FIX = {"stability": "bricksmith monitor stability check"}

_NAME = re.compile(r"`([^`]+(?:`\.`[^`]+)*)`|'([\w.]+)'")
_FLAGS = re.IGNORECASE | re.DOTALL
#: A statement the runner gave up on and cancelled (``SqlRunner`` with a timeout): the limit is in the text.
_CANCELLED = re.compile(r"timed out after (\d+(?:\.\d+)?) s and was cancelled", re.IGNORECASE)
_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (_CANCELLED, "cancelled"),
    (
        re.compile(
            r"TABLE_OR_VIEW_NOT_FOUND|table or view .*(?:cannot be found|not found)|TABLE_DOES_NOT_EXIST",
            re.IGNORECASE | re.DOTALL,
        ),
        "table",
    ),
    (
        re.compile(
            r"PERMISSION_DENIED|permission denied|does not have (?:USE|SELECT|MODIFY)|insufficient privileges",
            re.IGNORECASE,
        ),
        "permission",
    ),
    (
        re.compile(r"warehouse.*(?:stopped|not running|starting|is not available)|is not running", _FLAGS),
        "warehouse",
    ),
    (re.compile(r"timed? ?out|timeout|DEADLINE_EXCEEDED", _FLAGS), "timeout"),
)


def _object(text: str) -> str:
    """Return the first quoted name in ``text`` as ``a.b.c``, or an empty string."""
    found = _NAME.search(text)
    if found is None:
        return ""
    return (found.group(1) or found.group(2)).replace("`.`", ".")


def one_line(text: str, limit: int = MAX_REASON) -> str:
    """Return the first non-empty line of ``text``, cut to ``limit`` characters with an ellipsis."""
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return first if len(first) <= limit else first[: limit - 1].rstrip() + "…"


def short_reason(error: BaseException, panel: str = "") -> str:
    """Return one readable line for ``error``: a mapped reason for a common statement failure, else its first line."""
    text = str(error)
    kind = next((name for rule, name in _RULES if rule.search(text)), "")
    if kind == "cancelled":
        seconds = _CANCELLED.search(text)
        limit = seconds.group(1) if seconds else ""
        what = "billing query" if panel == "costs" else "query"
        return f"{what} timed out after {limit} s (cancelled); narrow the window or try again"
    if kind == "table":
        name = _object(text)
        fix = FIX.get(panel)
        base = f"table or view not found: {name}" if name else "table or view not found"
        return base + (
            f"; run `{fix}`"
            if fix
            else "; check that the monitor wrote it and that `[portal.monitoring]` scope is right"
        )
    if kind == "permission":
        name = _object(text)
        return "permission denied" + (f" on {name}" if name else "") + "; ask the owner for access"
    if kind == "warehouse":
        return "the SQL warehouse is stopped or unavailable; start it or set another with `--warehouse`"
    if kind == "timeout":
        return "the workspace did not answer in time; try again"
    summary = one_line(text)
    return f"{type(error).__name__}: {summary}" if summary else type(error).__name__

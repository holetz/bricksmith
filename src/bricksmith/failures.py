"""What a log may keep of a failure: the type of every error of the chain and where it was raised, never its text.

The text of an exception can quote an address, a token, a statement or a path, and a traceback prints the text of every
cause and the source lines too (docs/standards/design/read-outcomes.md, "Where the words come from").
"""

from __future__ import annotations

import traceback

#: The most errors one trail names; a longer chain says how it was cut.
MAX_ERRORS = 20


def _links(error: BaseException) -> list[tuple[str, BaseException]]:
    """Return the errors behind ``error``, as a traceback finds them: its cause, else its context, then its group."""
    found: list[tuple[str, BaseException]] = []
    if error.__cause__ is not None:
        found.append(("caused by", error.__cause__))
    elif error.__context__ is not None and not error.__suppress_context__:
        found.append(("while handling", error.__context__))
    if isinstance(error, BaseExceptionGroup):
        found += [("one of its errors", inner) for inner in error.exceptions]
    return found


def trail(error: BaseException) -> str:
    """Return the type of ``error`` and of every error behind it, each with its frames (file, line and function)."""
    lines: list[str] = []
    seen: set[int] = set()
    waiting = [("", error)]
    while waiting:
        link, found = waiting.pop(0)
        if id(found) in seen:
            continue
        if len(seen) >= MAX_ERRORS:
            lines.append(f"cut after {MAX_ERRORS} errors")
            break
        seen.add(id(found))
        lines.append(f"{link} {type(found).__name__}".strip())
        lines += [
            f"  {frame.f_code.co_filename}:{number} in {frame.f_code.co_name}"
            for frame, number in traceback.walk_tb(found.__traceback__)
        ]
        waiting += _links(found)
    return "\n".join(lines)


__all__ = ["MAX_ERRORS", "trail"]

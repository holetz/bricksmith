"""Short, readable reasons for a panel that is ``unknown`` because a statement or a call failed.

A workspace error can quote an address, a token, a statement or a path, so a panel says fixed words and the type of the
error, never its text (docs/standards/design/read-outcomes.md). The log keeps the types and the frames.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bricksmith.errors import BricksmithError

#: The command that writes the tables of a panel, by panel id (offered in the reason when its tables are missing).
FIX = {"stability": "bricksmith monitor stability check"}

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

#: What the kinds with one text say.
_SAID = {
    "permission": "permission denied; ask the owner for access",
    "warehouse": "the SQL warehouse is stopped or unavailable; start it or set another with `--warehouse`",
    "timeout": "the workspace did not answer in time; try again",
}

#: What a call to an AI provider that failed says, by the error's code; its text can quote the provider's answer.
_PROVIDER = {
    "ai_auth": "the AI provider has no credentials or refused them",
    "ai_rate_limit": "the AI provider is limiting the calls; wait and try again",
    "ai_timeout": "the AI provider did not answer in time",
    "ai_refused": "the AI provider refused the content",
    "config_error": "the AI provider cannot start",
}


def provider_reason(error: BricksmithError) -> str:
    """Return why a call to an AI provider failed, in fixed words; `bricksmith ai check` prints the provider's own.

    The setting to look at is told by the name of the provider and of the key, never by its value.
    """
    said = _PROVIDER.get(error.code, "the AI provider failed")
    setting = getattr(error, "setting", "")
    check = f"check {setting}, or " if setting else ""
    return f"{said} ({type(error).__name__}); {check}run `bricksmith ai check` to see why"


def short_reason(error: BaseException, panel: str = "") -> str:
    """Return one readable line for ``error``: a mapped reason for a common failure, else its type (and code)."""
    from bricksmith.app.guards import Refused  # noqa: PLC0415 - loaded where used
    from bricksmith.portal.work.source import WorkError, code_of  # noqa: PLC0415

    if isinstance(error, Refused) and isinstance(error.__cause__, WorkError):
        error = error.__cause__  # a summary built from a read of its own panel: the refusal is only the wrapper
    name = type(error).__name__
    if isinstance(error, WorkError):
        return f"{name} ({code_of(error)})"
    text = str(error)
    kind = next((name for rule, name in _RULES if rule.search(text)), "")
    if kind == "cancelled":
        seconds = _CANCELLED.search(text)
        limit = seconds.group(1) if seconds else ""
        what = "billing query" if panel == "costs" else "query"
        return f"{what} timed out after {limit} s (cancelled); narrow the window or try again"
    if kind == "table":
        fix = FIX.get(panel)
        return "table or view not found" + (
            f"; run `{fix}`"
            if fix
            else "; check that the monitor wrote it and that `[portal.monitoring]` scope is right"
        )
    return _SAID.get(kind, name)

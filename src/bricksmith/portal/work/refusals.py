"""Turn a work-source error into the HTTP refusal the screen shows.

A refused read says its code only: the launcher and git can quote the address of the remote. A refused write also says
the launcher's validation message, redacted, because it tells the person what to change.
"""

from __future__ import annotations

from typing import NoReturn

from bricksmith.app.guards import Refused
from bricksmith.ops.redact import redact_text
from bricksmith.portal.work.source import WorkConflictError, WorkError, code_of


def _refuse(error: Exception, message: str) -> NoReturn:
    if isinstance(error, WorkConflictError):
        text = f"the store changed since you loaded it ({code_of(error)}); reload and try again"
        raise Refused(409, text) from error
    if isinstance(error, WorkError):
        raise Refused(403 if error.code == "work-read-only" else 422, message) from error
    raise error


def refuse_read(error: Exception) -> NoReturn:
    """Raise the refusal of a read, with the code alone; an error that is not the work source's goes on as it is."""
    code = code_of(error) if isinstance(error, WorkError) else ""
    _refuse(error, f"the specs could not be read ({code})")


def refuse_write(error: Exception) -> NoReturn:
    """Raise the refusal of a write, with the code and the redacted message."""
    text = ""
    if isinstance(error, WorkError):
        text = f"{code_of(error)}: {redact_text(error.message)}" if error.message else code_of(error)
    _refuse(error, text)


__all__ = ["refuse_read", "refuse_write"]

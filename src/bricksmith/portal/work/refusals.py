"""Turn a work-source error into the HTTP refusal the screen shows.

Under a Databricks App, a panel that calls :func:`refuse_in_app` takes no write to the specs: the refusal comes before
the project's launcher starts, which is not told who is calling, and nothing pushes the store, so such a write would be
signed by the app and could be lost on restart.

A refused read says its code only: the launcher and git can quote the address of the remote. A refused write also says
the launcher's validation message, redacted, because it tells the person what to change.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NoReturn

from bricksmith.app.guards import Refused
from bricksmith.ops.redact import redact_text
from bricksmith.portal.work.source import WorkConflictError, WorkError, WorkRefusedError, code_of

if TYPE_CHECKING:
    from bricksmith.portal.panel import PortalContext

#: Fixed words: nothing configured is repeated in them.
APP_WRITES = (
    "this panel does not write to the specs in a Databricks App: a write would be recorded as the app's, not yours, "
    "and a restart can lose it. Write from a portal on your own machine (bricksmith portal serve) or with cq specs."
)


def writes_off(ctx: PortalContext) -> str:
    """Return why a panel takes no write to the specs from this caller, or ``""``; only an App request has a token."""
    return APP_WRITES if ctx.token is not None else ""


def refuse_in_app(ctx: PortalContext) -> None:
    """Refuse a write to the specs under a Databricks App; call it before anything that starts the launcher."""
    if why := writes_off(ctx):
        raise Refused(403, why)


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
    """Raise the refusal of a write: the portal's own words, else the code and the launcher's message, redacted."""
    if isinstance(error, WorkRefusedError):
        raise Refused(error.status, error.message) from error
    text = ""
    if isinstance(error, WorkError):
        text = f"{code_of(error)}: {redact_text(error.message)}" if error.message else code_of(error)
    _refuse(error, text)


__all__ = ["APP_WRITES", "refuse_in_app", "refuse_read", "refuse_write", "writes_off"]

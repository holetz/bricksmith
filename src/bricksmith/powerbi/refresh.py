"""Trigger a semantic model refresh and wait for its final state, for use inside a job task's ``run``.

::

    from bricksmith.portal.bi.powerbi import PowerBI
    from bricksmith.powerbi.refresh import wait_for_refresh
    from bricksmith.tasks import Task

    class RefreshSalesModel(Task):
        after = ("sales_summary",)

        def run(self, ctx):
            client = PowerBI(workspace_id="…", model_ids=["…"], tenant_id="…", client_id="…", secret=read_secret)
            return wait_for_refresh(client, "…", timeout_seconds=3600).payload()

A refresh already running (HTTP 409) is a warning: the wait follows that refresh instead of failing. A refresh that
ends ``failed``, ``cancelled`` or ``disabled`` raises :class:`RefreshFailed`, so the task and its dependents fail; a
refresh still running at ``timeout_seconds`` raises :class:`RefreshTimeout`.
"""

from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.portal.bi.semantic import AlreadyRunning, Refresh, SemanticError

if TYPE_CHECKING:
    from collections.abc import Callable

LOG = logging.getLogger(__name__)
COMPLETED = "completed"
FAILED_STATES = frozenset({"failed", "cancelled", "disabled"})


class RefreshFailed(SemanticError):  # noqa: N818 - reads as the outcome it reports
    """The refresh reached a failed final state."""


class RefreshTimeout(SemanticError):  # noqa: N818 - reads as the outcome it reports
    """The refresh did not reach a final state in time."""


class Refresher(Protocol):
    """What the wait asks of a semantic model provider."""

    def history(self, model: str, top: int = 10) -> list[Refresh]:
        """Return the newest ``top`` refreshes, newest first."""
        ...

    def trigger(self, model: str) -> None:
        """Ask for a refresh; raise :class:`AlreadyRunning` when one is running."""
        ...


@dataclass(frozen=True)
class RefreshResult:
    """The refresh the wait followed, whether it was already running, and how long the wait took."""

    model: str
    refresh: Refresh
    already_running: bool
    waited_seconds: float

    def payload(self) -> dict[str, Any]:
        """Return the result as JSON-able fields."""
        data = asdict(self)
        data["refresh"] = self.refresh.payload()
        return data


def _newest(client: Refresher, model: str) -> Refresh | None:
    found = client.history(model, top=1)
    return found[0] if found else None


def wait_for_refresh(  # noqa: PLR0913 - the model plus the injectable wait
    client: Refresher,
    model: str,
    *,
    poll_seconds: float = 30.0,
    timeout_seconds: float = 3600.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> RefreshResult:
    """Trigger a refresh of ``model`` and poll its history until that refresh is final; return it when completed."""
    started = clock()
    before = _newest(client, model)
    baseline = before.started if before else None
    # A refresh still open before the trigger (the one a 409 reports) is the one to follow; a final one is history.
    baseline_open = before is not None and before.status != COMPLETED and before.status not in FAILED_STATES
    already_running = False
    try:
        client.trigger(model)
    except AlreadyRunning:
        already_running = True
        LOG.warning("a refresh of %s is already running; waiting for it instead of starting another", model)
    deadline = started + timeout_seconds
    while True:
        current = _newest(client, model)
        ours = current is not None and (baseline_open or current.started != baseline)
        if current is not None and ours and current.status == COMPLETED:
            return RefreshResult(model, current, already_running, clock() - started)
        if current is not None and ours and current.status in FAILED_STATES:
            detail = f": {current.error}" if current.error else ""
            msg = f"the refresh of {model} ended {current.status}{detail}"
            raise RefreshFailed(msg)
        if clock() >= deadline:
            seen = current.status if current is not None and ours else "not visible yet"
            msg = f"the refresh of {model} did not finish within {timeout_seconds:g}s (last state {seen})"
            raise RefreshTimeout(msg)
        sleep(poll_seconds)


__all__ = ["RefreshFailed", "RefreshResult", "RefreshTimeout", "Refresher", "wait_for_refresh"]

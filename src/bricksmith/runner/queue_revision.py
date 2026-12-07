"""What a queue worker does when it runs another code revision than the one its queue opened with.

:func:`bricksmith.runner.queue.freeze_plan` records the opening revision (a commit or an artifact version) on every
row. Before it claims anything, :func:`bricksmith.runner.queue.run_worker` calls :func:`decide` with its own revision
and the project's :class:`RevisionPolicy`:

- a queue whose revision is unrecorded (``""``: opened without one, or by an older version) is ``legacy`` and a worker
  on the opening revision is ``same``; both run as before;
- a worker on another revision (an ``unknown`` or ``+dirty`` revision counts as another) follows the policy:
  ``refuse`` (the default) returns without claiming; ``adopt-if-compatible`` runs the frozen rows with the worker's
  own plan and code when every frozen task, its action and its dependencies are unchanged in that plan (tasks the
  new plan adds are allowed and not queued), and refuses otherwise.

The decision is logged once per worker on the ``bricksmith.runner.queue`` logger and returned on
:attr:`bricksmith.runner.queue.WorkerSummary.revision`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bricksmith.errors import ValidationError
from bricksmith.plan.model import RUN
from bricksmith.runner.queue import SKIPPED

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from bricksmith.plan import Plan
    from bricksmith.runner.queue import QueueRow

#: Policy: a worker on another revision claims nothing.
REFUSE = "refuse"
#: Policy: a worker on another revision runs the frozen rows when its plan still contains them unchanged.
ADOPT_IF_COMPATIBLE = "adopt-if-compatible"
#: The policies a project may declare.
POLICIES = (REFUSE, ADOPT_IF_COMPATIBLE)
#: Decision: the queue recorded no revision, so no policy applies.
LEGACY = "legacy"
#: Decision: the worker runs the revision the queue opened with.
SAME = "same"
#: Decision: the worker runs the frozen rows with its own plan and code.
ADOPTED = "adopted"
#: Decision: the worker claims nothing.
REFUSED = "refused"

_LOG = logging.getLogger("bricksmith.runner.queue")


@dataclass(frozen=True)
class RevisionPolicy:
    """What a worker on another code revision than its queue's does: ``mode`` is one of :data:`POLICIES`."""

    mode: str = REFUSE

    def __post_init__(self) -> None:
        """Refuse an unknown mode."""
        if self.mode not in POLICIES:
            msg = f"unknown revision policy {self.mode!r}; choose one of {', '.join(POLICIES)}"
            raise ValidationError(msg)


@dataclass(frozen=True)
class RevisionDecision:
    """One worker's decision: the queue's ``opened`` revision, the worker's ``running`` one and what it did."""

    worker: str
    opened: str
    running: str
    policy: str
    action: str
    reason: str = ""

    @property
    def refused(self) -> bool:
        """Tell whether the worker must claim nothing."""
        return self.action == REFUSED

    def to_dict(self) -> dict[str, str]:
        """Return the decision as plain values."""
        return {
            "worker": self.worker, "opened": self.opened, "running": self.running, "policy": self.policy,
            "action": self.action, "reason": self.reason,
        }  # fmt: skip


@dataclass(frozen=True)
class WorkerSetup:
    """What a worker runs after its decision: the plan, the code root and the fingerprint its rows must carry."""

    decision: RevisionDecision
    plan: Plan
    root: Path | str
    fingerprint: str


def compatibility(rows: Sequence[QueueRow], plan: Plan) -> str:
    """Return why ``plan`` cannot run the frozen ``rows``, or ``""`` when it can.

    Every frozen task must be in ``plan``, a skipped row must be a skipped entry and a runnable row a run entry, and
    each task's dependencies (restricted to the plan, as the queue stores them) must be the frozen ones exactly.
    """
    entries = {e.task_id: e for e in plan.entries}
    for row in rows:
        entry = entries.get(row.task_id)
        if entry is None:
            return f"{row.task_id} is no longer in the plan"
        if (row.state == SKIPPED) != (entry.action != RUN):
            return f"{row.task_id} is {'run' if entry.action == RUN else 'skipped'} by the new plan"
        depends = {d for d in entry.depends_on if d in entries}
        if depends != set(row.depends_on):
            return f"{row.task_id} depends on {sorted(depends)} instead of {sorted(row.depends_on)}"
    return ""


def decide(  # noqa: PLR0913 - the queue, the worker and the policy
    rows: Sequence[QueueRow],
    plan: Plan,
    root: Path | str,
    *,
    running: str,
    worker: str,
    policy: RevisionPolicy | None = None,
) -> WorkerSetup:
    """Decide what the worker on revision ``running`` runs for the frozen ``rows``, and log the decision once."""
    chosen = policy or RevisionPolicy()
    opened = rows[0].revision if rows else ""
    fingerprint = rows[0].plan_fingerprint if rows else plan.fingerprint

    def setup(action: str, reason: str = "", *, adopt: bool = False) -> WorkerSetup:
        decision = RevisionDecision(worker, opened, running, chosen.mode, action, reason)
        _log(decision)
        return WorkerSetup(decision, plan, root, fingerprint if adopt else plan.fingerprint)

    if not opened:
        return setup(LEGACY)
    if running == opened:
        return setup(SAME)
    if chosen.mode == ADOPT_IF_COMPATIBLE:
        reason = compatibility(rows, plan)
        return setup(REFUSED, reason) if reason else setup(ADOPTED, adopt=True)
    return setup(REFUSED, "the policy refuses another revision")


def _log(decision: RevisionDecision) -> None:
    level = logging.WARNING if decision.refused else logging.INFO
    detail = f" ({decision.reason})" if decision.reason else ""
    _LOG.log(
        level, "worker %s: queue opened at %s, worker runs %s, policy %s: %s%s", decision.worker,
        decision.opened or "an unrecorded revision", decision.running, decision.policy, decision.action, detail,
    )  # fmt: skip


__all__ = [
    "ADOPTED",
    "ADOPT_IF_COMPATIBLE",
    "LEGACY",
    "POLICIES",
    "REFUSE",
    "REFUSED",
    "SAME",
    "RevisionDecision",
    "RevisionPolicy",
    "WorkerSetup",
    "compatibility",
    "decide",
]

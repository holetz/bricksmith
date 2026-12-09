"""What a queue worker does when it runs another code revision than the one its queue opened with.

:func:`bricksmith.runner.queue.freeze_plan` records the opening revision (a commit or an artifact version) on every
row. Before it claims anything, :func:`bricksmith.runner.queue.run_worker` calls :func:`decide` with its own revision
and the project's :class:`RevisionPolicy`:

- a queue whose revision is unrecorded (``""``: opened without one, or by an older version) is ``legacy`` and a worker
  on the opening revision is ``same``; both run as before;
- a worker on another revision (an ``unknown`` or ``+dirty`` revision counts as another) follows the policy:
  ``refuse`` (the default) returns without claiming; ``adopt-if-compatible`` runs the frozen rows with the worker's
  own plan and code when every frozen task, its action and its dependencies are unchanged in that plan (tasks the
  new plan adds are allowed and not queued), and refuses otherwise; ``pin`` resolves the opening revision through
  the policy's ``artifact`` to :class:`PinnedRevision` (that revision's plan and the directory of its code, such as
  an unpacked versioned wheel) and runs the frozen rows from it, stamping the opening revision as provenance. A pin
  is refused when the opening revision is ``unknown`` or ``+dirty``, when ``artifact`` fails, or when the pinned
  plan is not the frozen one.

The decision is logged once per worker on the ``bricksmith.runner.queue`` logger and returned on
:attr:`bricksmith.runner.queue.WorkerSummary.revision`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bricksmith.errors import ValidationError
from bricksmith.plan.model import RUN
from bricksmith.runner.queue import EXCLUDED, SKIPPED
from bricksmith.storage.provenance import UNKNOWN

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from bricksmith.plan.model import Plan
    from bricksmith.runner.queue import QueueRow

#: Policy: a worker on another revision claims nothing.
REFUSE = "refuse"
#: Policy: a worker on another revision runs the frozen rows when its plan still contains them unchanged.
ADOPT_IF_COMPATIBLE = "adopt-if-compatible"
#: Policy: a worker on another revision runs the frozen rows from the opening revision's artifact.
PIN = "pin"
#: The policies a project may declare.
POLICIES = (REFUSE, ADOPT_IF_COMPATIBLE, PIN)
#: Decision: the queue recorded no revision, so no policy applies.
LEGACY = "legacy"
#: Decision: the worker runs the revision the queue opened with.
SAME = "same"
#: Decision: the worker runs the frozen rows with its own plan and code.
ADOPTED = "adopted"
#: Decision: the worker runs the frozen rows from the opening revision's artifact.
PINNED = "pinned"
#: Decision: the worker claims nothing.
REFUSED = "refused"

_LOG = logging.getLogger("bricksmith.runner.queue")


@dataclass(frozen=True)
class PinnedRevision:
    """The opening revision as a worker can run it: its plan and the directory its task code loads from."""

    plan: Plan
    root: Path | str


@dataclass(frozen=True)
class RevisionPolicy:
    """What a worker on another code revision than its queue's does: ``mode`` is one of :data:`POLICIES`.

    ``artifact`` resolves a revision to its :class:`PinnedRevision`; ``pin`` needs it.
    """

    mode: str = REFUSE
    artifact: Callable[[str], PinnedRevision] | None = None

    def __post_init__(self) -> None:
        """Refuse an unknown mode, and a pin with nothing to resolve the opening revision."""
        if self.mode not in POLICIES:
            msg = f"unknown revision policy {self.mode!r}; choose one of {', '.join(POLICIES)}"
            raise ValidationError(msg)
        if self.mode == PIN and self.artifact is None:
            msg = "the pin revision policy needs an artifact resolver"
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
    """What a worker runs after its decision.

    The plan, the code root, the fingerprint its rows must carry and the revision its writes record.
    """

    decision: RevisionDecision
    plan: Plan
    root: Path | str
    fingerprint: str
    revision: str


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
        # An operator-excluded row is a run entry the operator took out of this run, so the new plan must still run it.
        frozen_skipped = row.state == SKIPPED and row.origin != EXCLUDED
        if frozen_skipped != (entry.action != RUN):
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

    def setup(
        action: str, reason: str = "", *, adopt: bool = False, pinned: PinnedRevision | None = None
    ) -> WorkerSetup:
        decision = RevisionDecision(worker, opened, running, chosen.mode, action, reason)
        _log(decision)
        if pinned is not None:
            return WorkerSetup(decision, pinned.plan, pinned.root, fingerprint, opened)
        return WorkerSetup(decision, plan, root, fingerprint if adopt else plan.fingerprint, running)

    if not opened:
        return setup(LEGACY)
    if running == opened and not _unreproducible(running):
        return setup(SAME)
    if chosen.mode == ADOPT_IF_COMPATIBLE:
        reason = compatibility(rows, plan)
        return setup(REFUSED, reason) if reason else setup(ADOPTED, adopt=True)
    if chosen.mode == PIN and chosen.artifact is not None:
        pinned, reason = _pin(chosen.artifact, opened, fingerprint)
        return setup(PINNED, pinned=pinned) if pinned is not None else setup(REFUSED, reason)
    return setup(REFUSED, "the policy refuses another revision")


def _unreproducible(revision: str) -> bool:
    """Tell whether ``revision`` names no reproducible code: an ``unknown`` or ``+dirty`` revision is never the same."""
    return revision == UNKNOWN or revision.endswith("+dirty")


def _pin(artifact: Callable[[str], PinnedRevision], opened: str, fingerprint: str) -> tuple[PinnedRevision | None, str]:
    """Return the opening revision's artifact, or ``None`` and why it cannot be pinned."""
    if _unreproducible(opened):
        return None, f"the opening revision {opened} cannot be pinned"
    try:
        pinned = artifact(opened)
    except Exception as error:  # noqa: BLE001 - any resolver failure refuses the pin, with its cause
        return None, f"the artifact of {opened} could not be resolved: {error}"
    if pinned.plan.fingerprint != fingerprint:
        return None, f"the artifact of {opened} plans another run than the frozen one"
    return pinned, ""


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
    "PIN",
    "PINNED",
    "POLICIES",
    "REFUSE",
    "REFUSED",
    "SAME",
    "PinnedRevision",
    "RevisionDecision",
    "RevisionPolicy",
    "WorkerSetup",
    "compatibility",
    "decide",
]

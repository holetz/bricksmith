"""The queue's reaper and status: release dead workers' claims to ``suspect`` and close their run records.

A worker that died leaves its row ``claimed`` and its run record ``running``. :func:`reap_queue` reads the run's rows
once and finds every claim whose worker is dead: its lease expired, or its owner is a process of this host that no
longer exists (:func:`process_alive`; a process of another host is unknown and relies on its lease). Each such claim
goes to ``suspect`` (:func:`bricksmith.runner.queue.lost_claim` with ``immediate``), so the task runs alone next; a
claim that already ran as a suspect fails ``suspect_lost``. With a run log it then closes, as ``abandoned``, the run's
record when no claim stays live, and every other running record whose processes are known to have ended
(:func:`bricksmith.ops.runlog.reap_runs`). It writes only with ``apply=True``; every row change is one conditional
:meth:`~bricksmith.runner.queue.QueueStore.mark`, and a row that changed meanwhile (a heartbeat) is left alone.

:func:`queue_status` reads the same rows and reports counts per state, the live claims, the suspects and the reap it
would apply, writing nothing. :func:`~bricksmith.runner.queue.freeze_plan` runs the reaper with ``apply=True`` when a
queue opens and when a restart adopts it.
"""

from __future__ import annotations

import os
import re
import socket
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bricksmith.ops.runlog import reap_runs
from bricksmith.runner.queue import CLAIMED, SUSPECT, AttemptBudget, QueueRow, lost_claim
from bricksmith.runner.queue_marks import RowChange

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from bricksmith.ops.runlog import ReapedRun
    from bricksmith.runner.queue import QueueStore

_IDENTITY = re.compile(r"^(?P<host>.+)-(?P<pid>\d+)(?:-[0-9a-f]{8})?$")


def process_alive(identity: str, *, host: str | None = None) -> bool | None:
    """Tell whether the process ``<host>-<pid>`` (or a worker id ``<host>-<pid>-<suffix>``) still exists.

    ``None`` when it cannot be known: another host than ``host`` (default: this one), an identity that is not of that
    form, or a platform where probing a pid is not harmless.
    """
    found = _IDENTITY.match(identity)
    if found is None or found["host"] != (host or socket.gethostname()) or os.name == "nt":
        return None
    try:
        os.kill(int(found["pid"]), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None
    return True


def _dead(row: QueueRow, now: float, alive: Callable[[str], bool | None]) -> bool:
    return row.state == CLAIMED and (row.lease_until < now or alive(row.owner) is False)


@dataclass(frozen=True)
class QueueReap:
    """What a reap changes (``applied``: whether it was written): row changes and the run records it closes."""

    run_id: str
    changes: tuple[RowChange, ...]
    closed: tuple[ReapedRun, ...] = ()
    applied: bool = False

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {
            "run_id": self.run_id,
            "changes": [c.to_dict() for c in self.changes],
            "closed": [c.to_dict() for c in self.closed],
            "applied": self.applied,
        }

    def lines(self) -> list[str]:
        """Return the text form: one line per row change and closed record."""
        lines = [f"{c.task_id}  {c.before} -> {c.after}" for c in self.changes]
        lines += [f"run {c.run_id}  running -> abandoned ({c.reason})" for c in self.closed]
        return lines or ["nothing to reap"]


def reap_queue(  # noqa: PLR0913 - the queue, the time, the liveness and the run log
    store: QueueStore,
    run_id: str,
    *,
    now: float | None = None,
    alive: Callable[[str], bool | None] = process_alive,
    runlog: Path | None = None,
    apply: bool = False,
) -> QueueReap:
    """Release the claims of dead workers to ``suspect`` and close the run records they left open.

    ``now`` defaults to the wall clock. ``runlog`` is the project's run log store; without it only rows change.
    """
    stamp = time.time() if now is None else now
    rows = store.rows(run_id)
    planned = [
        (row, change)
        for row in rows
        if _dead(row, stamp, alive) and (change := lost_claim(row, immediate=True)) is not None
    ]
    changes: list[RowChange] = []
    for row, change in planned:
        if apply and not _won(store, row, change, stamp):
            continue
        changes.append(RowChange(row.task_id, row.state, str(change["state"])))
    reaped = {row.task_id for row, _ in planned}
    live = [r for r in rows if r.state == CLAIMED and r.task_id not in reaped]
    closed: list[ReapedRun] = []
    if runlog is not None and runlog.is_file():
        # Only a reap that released a dead claim is evidence the run died; a run between two claims is healthy.
        dead_runs = (run_id,) if planned and not live else ()
        closed = reap_runs(runlog, alive=alive, dead_runs=dead_runs, apply=apply)
    return QueueReap(run_id, tuple(changes), tuple(closed), applied=apply)


def _won(store: QueueStore, row: QueueRow, change: Mapping[str, object], now: float) -> bool:
    store.mark(row, changes=change, now=now)
    current = next((r for r in store.rows(row.run_id) if r.task_id == row.task_id), None)
    return current is not None and (current.state, current.updated) == (change["state"], now)


@dataclass(frozen=True)
class Claim:
    """One live claim: its task, owner, the seconds its lease has left and whether it runs as a suspect."""

    task_id: str
    owner: str
    seconds_left: float
    suspect: bool

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {
            "task_id": self.task_id,
            "owner": self.owner,
            "seconds_left": round(self.seconds_left, 1),
            "suspect": self.suspect,
        }


@dataclass(frozen=True)
class QueueStatus:
    """The run's rows at a glance, and the reap the status would apply with ``--reap``."""

    run_id: str
    counts: Mapping[str, int]
    claims: tuple[Claim, ...]
    suspects: tuple[str, ...]
    attempts: int
    budget: AttemptBudget | None
    reap: QueueReap

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        budget = None if self.budget is None else {"task": self.budget.task, "queue": self.budget.queue}
        return {
            "run_id": self.run_id,
            "counts": dict(self.counts),
            "claims": [c.to_dict() for c in self.claims],
            "suspects": list(self.suspects),
            "attempts": self.attempts,
            "budget": budget,
            "reap": self.reap.to_dict(),
        }

    def lines(self) -> list[str]:
        """Return the text form."""
        counts = "  ".join(f"{state} {n}" for state, n in sorted(self.counts.items()))
        lines = [f"run {self.run_id}  {counts}", f"attempts {self.attempts}" + self._budget()]
        lines += [
            f"claimed  {c.task_id}  by {c.owner}  {c.seconds_left:.0f} s left" + ("  (suspect)" if c.suspect else "")
            for c in self.claims
        ]
        lines += [f"suspect  {task}" for task in self.suspects]
        verb = "reaped" if self.reap.applied else "would reap (pass --reap)"
        lines += [f"{verb}  {line}" for line in self.reap.lines()] if self.reap.changes or self.reap.closed else []
        return lines

    def _budget(self) -> str:
        if self.budget is None or self.budget.queue is None:
            return ""
        return f" of {self.budget.queue}"


def queue_status(  # noqa: PLR0913 - the queue, the time, the liveness, the run log and the budget
    store: QueueStore,
    run_id: str,
    *,
    now: float | None = None,
    alive: Callable[[str], bool | None] = process_alive,
    runlog: Path | None = None,
    budget: AttemptBudget | None = None,
    reap: bool = False,
) -> QueueStatus:
    """Return the status of ``run_id``; with ``reap`` the reap is applied first and the status read after it."""
    stamp = time.time() if now is None else now
    done = reap_queue(store, run_id, now=stamp, alive=alive, runlog=runlog, apply=reap)
    rows: Sequence[QueueRow] = store.rows(run_id)
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.state] = counts.get(row.state, 0) + 1
    claims = tuple(
        Claim(r.task_id, r.owner, r.lease_until - stamp, r.suspect) for r in rows if r.live(stamp)
    )  # fmt: skip
    suspects = tuple(r.task_id for r in rows if r.state == SUSPECT)
    attempts = sum(r.claims for r in rows)
    return QueueStatus(run_id, counts, claims, suspects, attempts, budget, done)


__all__ = ["Claim", "QueueReap", "QueueStatus", "process_alive", "queue_status", "reap_queue"]

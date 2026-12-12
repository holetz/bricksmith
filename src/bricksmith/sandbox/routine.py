"""The ``sandbox-sweep`` routine: ``sandbox sweep`` as routine findings.

Read-only by default: every object the sweep would drop is a warning finding (``sandbox_expired`` for an expired owner
tag, ``sandbox_untagged`` for an untagged object unchanged past ``untagged_days``) and the run is ``attention``. With
``apply = true`` the candidates are dropped, each is an info finding of the same code and the run is ``ok``. A project
with no ``[sandbox]`` table has nothing to sweep (``ok``); a refused scope or an unreadable workspace is ``unknown``.

Options (``[routines.sandbox-sweep] options``): ``apply`` (default ``false``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.errors import BricksmithError, ValidationError
from bricksmith.routines.model import ATTENTION, OK, RoutineFinding, RoutineResult
from bricksmith.routines.model import UNKNOWN as UNKNOWN_STATE
from bricksmith.sandbox.config import load_sandbox

if TYPE_CHECKING:
    from bricksmith.routines.model import RoutineContext
    from bricksmith.sandbox.sweep import CatalogLister

CODES = {"expired": "sandbox_expired", "untagged": "sandbox_untagged"}


def _lister(context: RoutineContext) -> CatalogLister:
    """Return the workspace-backed lister of the run's explicit context; tests replace this."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration, loaded where used
    from bricksmith.sandbox.sweep import WorkspaceLister  # noqa: PLC0415

    if context.execution is None:
        msg = "sweeping the sandbox needs an explicit execution context"
        raise ValidationError(msg)
    return WorkspaceLister(Clients(context.execution).workspace())


def sandbox_sweep(context: RoutineContext) -> RoutineResult:
    """Report (or with ``apply`` drop) the sandbox objects past their expiry; see the module docstring."""
    from bricksmith.sandbox.sweep import sweep  # noqa: PLC0415 - loaded where used

    apply = context.options.get("apply", False)
    if not isinstance(apply, bool):
        msg = "sandbox-sweep option apply must be true or false"
        raise ValidationError(msg)
    try:
        if load_sandbox(context.root) is None:
            return RoutineResult(OK, (), (), "no [sandbox] table declared, nothing to sweep")
        if context.execution is None:
            return RoutineResult(UNKNOWN_STATE, (), (), "sweeping the sandbox needs an explicit execution context")
        report = sweep(context.root, context.execution, _lister(context), apply=apply, today=context.clock().date())
    except (BricksmithError, OSError, ValueError) as error:
        return RoutineResult(UNKNOWN_STATE, (), (), f"the sandbox cannot be swept: {error}")
    severity = "info" if report.applied else "warning"
    done = set(report.dropped)
    shown = [d for d in report.candidates if d.full_name in done] if report.applied else list(report.candidates)
    findings = tuple(RoutineFinding(CODES[d.reason], severity, d.full_name, f"{d.kind} {d.reason}") for d in shown)
    failures = tuple(RoutineFinding("sandbox_drop_failed", "critical", name, error) for name, error in report.failed)
    verb = "dropped" if report.applied else "would drop"
    summary = f"sandbox {report.target}: {verb} {len(findings)} object(s)"
    if failures:
        summary += f"; {len(failures)} drop(s) failed"
    return RoutineResult(
        ATTENTION if failures or (findings and not report.applied) else OK,
        findings + failures,
        (),
        summary,
    )

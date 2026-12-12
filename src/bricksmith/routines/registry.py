"""The built-in routines as ``name -> "module:function"``, imported only when one runs."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

from bricksmith.errors import ValidationError
from bricksmith.routines.model import ATTENTION, FAILED, OK, RoutineFinding, RoutineResult

if TYPE_CHECKING:
    from bricksmith.routines.model import Routine, RoutineContext

#: Later routines add one line each; the function is imported on use, never at discovery.
BUILTINS: dict[str, str] = {
    "doctor": "bricksmith.routines.registry:doctor",
    "platform-impact": "bricksmith.platformkb.routine:platform_impact",
    "finops": "bricksmith.costs.routine:finops",
    "genie": "bricksmith.dab.genie_routine:run",
    "maintenance": "bricksmith.evolution.routine:maintenance",
    "governance-drift": "bricksmith.governance.routine:governance_drift",
    "sandbox-sweep": "bricksmith.sandbox.routine:sandbox_sweep",
    "code-backup": "bricksmith.ops.backup_routine:code_backup",
    "stability": "bricksmith.monitor.stability.routine:stability",
}


def doctor(context: RoutineContext) -> RoutineResult:
    """Run the offline project doctor: a failed check is a finding, and any failure makes the run ``failed``."""
    from bricksmith.doctor import FAILED as CHECK_FAILED  # noqa: PLC0415 - loaded where used
    from bricksmith.doctor import run_doctor  # noqa: PLC0415

    report = run_doctor(context.root)
    findings = tuple(
        RoutineFinding(f.code, "warning", f.check, f"{f.detail}; {f.instruction}" if f.instruction else f.detail)
        for f in report.findings
        if f.status == CHECK_FAILED
    )
    if report.failed:
        return RoutineResult(FAILED, findings, (), f"{len(findings)} prerequisite check(s) failed")
    return RoutineResult(OK if not findings else ATTENTION, findings, (), "every prerequisite check passed")


def load_routine(implementation: str) -> Routine:
    """Import ``module:function`` and return the routine; a bad path is a ``validation_error``."""
    module_name, _, function = implementation.partition(":")
    try:
        routine = getattr(importlib.import_module(module_name), function)
    except (ImportError, AttributeError) as error:
        msg = f"routine implementation {implementation!r} cannot be loaded: {type(error).__name__}: {error}"
        raise ValidationError(msg) from None
    if not callable(routine):
        msg = f"routine implementation {implementation!r} is not callable"
        raise ValidationError(msg)
    return routine  # type: ignore[no-any-return]

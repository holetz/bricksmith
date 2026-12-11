"""Sustainment routines: named, read-only-by-default checks with a cadence, a common result and a run ledger."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.routines.config import RoutineSpec, load_routines
    from bricksmith.routines.model import Routine, RoutineContext, RoutineFinding, RoutineResult

__all__ = ["Routine", "RoutineContext", "RoutineFinding", "RoutineResult", "RoutineSpec", "load_routines"]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "Routine": ".model",
        "RoutineContext": ".model",
        "RoutineFinding": ".model",
        "RoutineResult": ".model",
        "RoutineSpec": ".config",
        "load_routines": ".config",
    },
)

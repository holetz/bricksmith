"""``panel check``: run every applicable validator of a panel and report once; stdlib at import."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.panelcheck.runner import (
        FAILED,
        NOT_VERIFIED,
        PASSED,
        Check,
        Entry,
        Finding,
        PanelReport,
        run_checks,
    )

__all__ = ["FAILED", "NOT_VERIFIED", "PASSED", "Check", "Entry", "Finding", "PanelReport", "run_checks"]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "Check": ".runner",
        "Entry": ".runner",
        "FAILED": ".runner",
        "Finding": ".runner",
        "NOT_VERIFIED": ".runner",
        "PASSED": ".runner",
        "PanelReport": ".runner",
        "run_checks": ".runner",
    },
)

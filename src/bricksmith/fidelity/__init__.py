"""The fidelity sheet: map each requested panel element to the element built for it; stdlib only."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.fidelity.checks import FidelityReport, Finding, built_elements, check_sheet
    from bricksmith.fidelity.sheet import Entry, Sheet, load_sheet, parse_sheet

__all__ = [
    "Entry",
    "FidelityReport",
    "Finding",
    "Sheet",
    "built_elements",
    "check_sheet",
    "load_sheet",
    "parse_sheet",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "Entry": ".sheet",
        "FidelityReport": ".checks",
        "Finding": ".checks",
        "Sheet": ".sheet",
        "built_elements": ".checks",
        "check_sheet": ".checks",
        "load_sheet": ".sheet",
        "parse_sheet": ".sheet",
    },
)

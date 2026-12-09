"""Validators for finished report files: three-state verdicts, never generation; stdlib at import."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.reportfiles.validators import (
        FAILED,
        NOT_VERIFIED,
        PASSED,
        Finding,
        Verdict,
        validate_fields,
        validate_parity,
        validate_references,
        validate_schema,
    )

__all__ = [
    "FAILED",
    "NOT_VERIFIED",
    "PASSED",
    "Finding",
    "Verdict",
    "validate_fields",
    "validate_parity",
    "validate_references",
    "validate_schema",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "FAILED": ".validators",
        "Finding": ".validators",
        "NOT_VERIFIED": ".validators",
        "PASSED": ".validators",
        "Verdict": ".validators",
        "validate_fields": ".validators",
        "validate_parity": ".validators",
        "validate_references": ".validators",
        "validate_schema": ".validators",
    },
)

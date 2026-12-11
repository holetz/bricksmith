"""Translate Databricks SDK exceptions into the stable ``PlatformError`` family.

The SDK is never imported: an exception counts as a platform failure when a class in its MRO lives in a
``databricks.`` module, matched by class name, so the root import stays light.
"""

from __future__ import annotations

from bricksmith.errors import (
    BricksmithError,
    PlatformAuthError,
    PlatformError,
    PlatformNotFoundError,
    PlatformPermissionError,
    PlatformUnavailableError,
)

_BY_NAME: dict[str, type[BricksmithError]] = {
    "Unauthenticated": PlatformAuthError,
    "PermissionDenied": PlatformPermissionError,
    "NotFound": PlatformNotFoundError,
    "ResourceDoesNotExist": PlatformNotFoundError,
    "TooManyRequests": PlatformUnavailableError,
    "TemporarilyUnavailable": PlatformUnavailableError,
    "DeadlineExceeded": PlatformUnavailableError,
    "ResourceExhausted": PlatformUnavailableError,
    "InternalError": PlatformUnavailableError,
}


def translate(error: BaseException) -> BricksmithError | None:
    """Return the platform error for an SDK exception, or ``None`` for anything else (a real bug)."""
    sdk_classes = [c for c in type(error).__mro__ if c.__module__.startswith("databricks.")]
    if not sdk_classes:
        return None
    kind: type[BricksmithError] = PlatformError
    for cls in sdk_classes:
        if cls.__name__ in _BY_NAME:
            kind = _BY_NAME[cls.__name__]
            break
    else:
        if not any(c.__name__ == "DatabricksError" for c in sdk_classes):
            return None
    translated = kind(f"{type(error).__name__}: {error}")
    translated.__cause__ = error
    return translated

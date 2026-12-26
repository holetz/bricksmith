"""What a screen may show of a configured value: the text with everything that looks like a secret hidden.

A reason never shows a value: it names the setting (docs/standards/design/read-outcomes.md, "Where the words come
from"). This is for the values a screen shows on purpose, such as a declared path or the name of a dimension: a password
in an address or a token pasted by mistake is hidden, and the rest stays readable.
"""

from __future__ import annotations

from typing import Any

from bricksmith.ops.redact import redact_text


def clean(value: Any) -> Any:  # noqa: ANN401 - any JSON value, returned in the same shape
    """Return ``value`` with every text of it through :func:`bricksmith.ops.redact.redact_text`, whole and never cut."""
    if isinstance(value, str):
        return redact_text(value, limit=len(value) + 1)
    if isinstance(value, dict):
        return {clean(key): clean(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [clean(item) for item in value]
    return value


__all__ = ["clean"]

"""The Databricks SDK's log records, masked while a server of this package runs.

The SDK logs the text of an error, for instance when it cannot read the host's metadata, and that text can quote a
token or an address with its password. The portal and the monitoring app call :func:`mask_sdk_log`; a project that only
imports the library keeps its logging as it is (docs/standards/design/read-outcomes.md).
"""

from __future__ import annotations

import logging

from bricksmith.failures import trail
from bricksmith.ops.redact import redact_text

#: Every logger the SDK creates. A filter of a logger does not see the records of its children, so each one is named.
_CHILDREN = ("data_plane", "mixins.files", "mixins.files_utils", "oauth", "oidc", "retries", "useragent")
LOGGERS = ("databricks.sdk", *(f"databricks.sdk.{child}" for child in _CHILDREN))


class _Masked(logging.Filter):
    """Mask the message of a record and drop the text of its exception; the level stays."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Rewrite ``record`` in place and let it through."""
        try:
            text = record.getMessage()
        except Exception:  # noqa: BLE001 - arguments that do not fit the message: keep the message alone
            text = str(record.msg)
        text = redact_text(text, limit=len(text) + 1)
        error = record.exc_info[1] if isinstance(record.exc_info, tuple) else None
        if error is not None:
            text = f"{text}\n{trail(error)}"  # the types and the frames, never a text
        record.msg, record.args = text, ()
        record.exc_info = record.exc_text = record.stack_info = None
        return True


_FILTER = _Masked()


def mask_sdk_log() -> None:
    """Put the mask on every logger of the SDK; asking again changes nothing."""
    for name in LOGGERS:
        logging.getLogger(name).addFilter(_FILTER)


__all__ = ["LOGGERS", "mask_sdk_log"]

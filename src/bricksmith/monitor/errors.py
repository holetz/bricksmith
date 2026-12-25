"""Errors of the monitoring capability."""

from __future__ import annotations

from bricksmith.errors import ValidationError


class MonitorError(ValidationError):
    """A reference, bin definition, rule or input cannot be used; raised before any metric is invented."""

    code = "monitor_invalid"


class StatementError(MonitorError):
    """The warehouse refused a statement; the message is the warehouse's own and can quote the statement.

    A command prints it to the person who ran it. A screen, an API answer and a log say
    :func:`bricksmith.monitor.operations.read_failure` instead.
    """

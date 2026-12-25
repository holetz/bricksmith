"""The operations both monitors expose to a workspace surface.

Reads of status, alerts, actions and runs, and one write, the decision on an alert.

:class:`Operations` is the structural contract of :class:`bricksmith.monitor.stability.ops.Operations` and
:class:`bricksmith.monitor.model.ops.ModelOperations`; a surface depends on it and owns no query. :class:`Sql` is what
either needs of a SQL runner (see :mod:`bricksmith.monitor.stability.sql`).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from bricksmith.errors import BricksmithError, PlatformAuthError, PlatformError
from bricksmith.monitor.errors import StatementError

if TYPE_CHECKING:
    from collections.abc import Mapping

SERIES_LIMIT = 5000  # the most points one read of a series returns


@dataclass(frozen=True)
class SeriesRead:
    """The points of a series in ascending period order, and what the read's limit left out of it.

    ``since`` is empty when every point was read; otherwise it is the oldest period of ``points`` and older ones exist.
    ``partial`` says that this one period alone passes the limit: ``points`` then holds only its worst readings.
    """

    points: list[dict[str, Any]]
    since: str = ""
    partial: bool = False

    @property
    def cut(self) -> dict[str, Any] | None:
        """Return ``{"since", "partial"}`` for a surface to say, or ``None`` when the series is whole."""
        return {"since": self.since, "partial": self.partial} if self.since else None


def newest_periods(rows: list[dict[str, Any]], period: str) -> SeriesRead:
    """Build the read from ``rows`` in descending period order, fetched with one row more than :data:`SERIES_LIMIT`.

    The extra row tells a series of exactly the limit from a longer one. The oldest period of a cut read is dropped
    when the limit split it, so every period returned is whole; the only period of a read is kept and marked partial.
    """
    if len(rows) <= SERIES_LIMIT:
        return SeriesRead(rows[::-1])
    kept, first_out = rows[:SERIES_LIMIT], rows[SERIES_LIMIT][period]
    whole = [r for r in kept if r[period] != first_out]
    points = (whole or kept)[::-1]
    return SeriesRead(points, str(points[0][period]), partial=not whole)


RESPONSE_DAYS = 90  # the window of the response time, over the date of the first decision
RESPONSE_MINIMUM = 5  # the alerts it takes for a median to mean something


@dataclass(frozen=True)
class Response:
    """How long the alerts first decided on in the last :data:`RESPONSE_DAYS` days had waited, in whole days.

    ``alerts`` counts the ones with a known wait; ``days`` is their median, ``None`` below :data:`RESPONSE_MINIMUM`.
    ``undated`` counts the ones stored before the table kept the first date. ``started`` is false while the table has
    no such column: the next run adds it.
    """

    alerts: int = 0
    days: int | None = None
    undated: int = 0
    started: bool = True

    def payload(self) -> dict[str, Any]:
        """Return the figure with its window and its minimum, for a surface to say."""
        return {**asdict(self), "window_days": RESPONSE_DAYS, "minimum": RESPONSE_MINIMUM}


def response_since(now: str) -> str:
    """Return the first day of the window that ends on ``now`` (an ISO time)."""
    return (date.fromisoformat(now[:10]) - timedelta(days=RESPONSE_DAYS)).isoformat()


def response_statement(first_seen: str, actions: str, entity: str) -> str:
    """Return the one statement behind :class:`Response`; ``:since`` is the first day of its window.

    ``first_seen`` is a select of ``entity``, ``alert_id`` and ``first_seen``; ``actions`` the table of decisions. The
    median is a wait that happened (``percentile_disc``), so it is a whole number of days.
    """
    return (
        "SELECT count(`wait`) AS `alerts`, percentile_disc(0.5) WITHIN GROUP (ORDER BY `wait`) AS `days`,\n"  # noqa: S608 - names checked by table_name
        "  count(*) - count(`wait`) AS `undated`\n"
        "FROM (SELECT CASE WHEN f.first_action_at >= s.first_seen\n"
        "    THEN datediff(to_date(f.first_action_at), to_date(s.first_seen)) END AS `wait`\n"
        f"  FROM ({first_seen}) s\n"
        f"  JOIN (SELECT {entity}, alert_id, min(created_at) AS first_action_at FROM {actions}\n"
        f"        GROUP BY {entity}, alert_id) f ON s.{entity} = f.{entity} AND s.alert_id = f.alert_id\n"
        "  WHERE f.first_action_at >= :since) w"
    )


def count_of(value: object) -> int:
    """Return a count as an integer; the warehouse answers numbers as text, and a missing one is zero."""
    return int(float(str(value))) if value not in (None, "") else 0


def response_of(rows: list[dict[str, Any]]) -> Response:
    """Build the figure from the row of :func:`response_statement`."""
    row = rows[0] if rows else {}
    alerts = count_of(row.get("alerts"))
    days = count_of(row.get("days")) if alerts >= RESPONSE_MINIMUM else None
    return Response(alerts, days, count_of(row.get("undated")))


def lacks_column(error: BaseException, column: str) -> bool:
    """Tell whether a statement failed because the table has no ``column`` yet (made by an earlier release)."""
    return "UNRESOLVED_COLUMN" in str(error) and re.search(rf"name `(?:[^`]+`\.`)*{column}`", str(error)) is not None


@dataclass(frozen=True)
class ListRead:
    """The rows of a list in its own order; ``more`` says that the list goes on past the read's limit."""

    rows: list[dict[str, Any]]
    more: bool = False

    @property
    def cut(self) -> dict[str, Any] | None:
        """Return ``{"limit"}`` for a surface to say, or ``None`` when the list is whole."""
        return {"limit": len(self.rows)} if self.more else None


def first_rows(rows: list[dict[str, Any]]) -> ListRead:
    """Build the read from ``rows`` fetched with one row more than :data:`SERIES_LIMIT`."""
    return ListRead(rows[:SERIES_LIMIT], more=len(rows) > SERIES_LIMIT)


def latest_decisions_statement(actions: str, columns: tuple[str, ...], entity: str, *, one: bool) -> str:
    """Return the SQL giving the latest decision of each alert, of the ``entity`` named by a parameter or of all.

    One row per alert, whatever the length of its history, so the decision a person saw is never beyond a limit.
    """
    names = ", ".join(f"`{c}`" for c in columns)
    where = f" WHERE `{entity}` = :{entity}" if one else ""
    return (
        f"SELECT {names} FROM (SELECT {names}, row_number() OVER (PARTITION BY `{entity}`, `alert_id`\n"  # noqa: S608 - names checked by table_name
        f"  ORDER BY `created_at` DESC, `action_id` DESC) AS rn FROM {actions}{where}) d WHERE rn = 1"
    )


_FAILURES = (
    (
        r"permission_denied|permission denied|does not have|insufficient_permissions",
        "the grants do not allow it",
    ),
    (
        r"table_or_view_not_found|cannot be found|table_does_not_exist",
        "a table it reads was not found",
    ),
    (r"timed? ?out|timeout|deadline_exceeded|did not finish", "the workspace did not answer in time"),
    (r"warehouse", "the SQL warehouse did not run it"),
)


def read_failure(error: BaseException) -> str:
    """Return why a read failed in fixed words, never the text of ``error``.

    That text can quote the statement, a workspace address or a setting, and any of them can carry a secret.
    """
    text = str(error)
    return next((words for rule, words in _FAILURES if re.search(rule, text, re.IGNORECASE)), "the statement failed")


def failure_of(error: BaseException) -> str:
    """Return why a read failed for the report of a run: the package's own words, else fixed words and the type."""
    if isinstance(error, BricksmithError) and not isinstance(error, (StatementError, PlatformError, PlatformAuthError)):
        return error.message
    return f"{read_failure(error)} ({type(error).__name__})"


class Sql(Protocol):
    """What the operations need of a SQL runner."""

    def run(self, statement: str, params: Mapping[str, object] | None = None) -> list[dict[str, Any]]:
        """Execute ``statement`` with named ``params`` and return its rows."""
        ...


@runtime_checkable
class Operations(Protocol):
    """Read and decide on the monitoring tables of one scope through a warehouse."""

    def status(self) -> list[dict[str, Any]]:
        """Return one row per monitored entity with its status (worst first)."""
        ...

    def alerts(self, name: str | None = None, /) -> list[dict[str, Any]]:
        """Return the open alerts with their latest action, of one entity or of all."""
        ...

    def actions(self, name: str | None = None, /) -> list[dict[str, Any]]:
        """Return the action history, newest first."""
        ...

    def runs(self, name: str | None = None, /, limit: int = 20) -> list[dict[str, Any]]:
        """Return the latest runs, newest first."""
        ...

    def decide(
        self, name: str, /, *, alert_id: str, action: str, reason: str, author: str, **extra: str
    ) -> dict[str, Any]:
        """Append a human action on an alert of the entity ``name`` and return the row written."""
        ...


__all__ = [
    "RESPONSE_DAYS",
    "RESPONSE_MINIMUM",
    "SERIES_LIMIT",
    "ListRead",
    "Operations",
    "Response",
    "SeriesRead",
    "Sql",
    "count_of",
    "failure_of",
    "first_rows",
    "lacks_column",
    "latest_decisions_statement",
    "newest_periods",
    "read_failure",
    "response_of",
    "response_since",
    "response_statement",
]

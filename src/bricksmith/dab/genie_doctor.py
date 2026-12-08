"""One read-only health pass over a declared Genie agent, with a stable code per check.

:func:`diagnose` answers six questions, each one :class:`Check` whose status is ``ok``, ``failed`` or ``unknown``:

======  ================================================================================================
GD001   the agent is reachable: its deployed id resolves
GD002   the warehouse it runs on is ``RUNNING``
GD003   the declared consumers hold the grants on its sources (:func:`bricksmith.dab.genie_grants.check_grants`)
GD004   the last finished stored benchmark run is recent enough and passes enough of its questions
GD005   the share of failed messages in the recent window stays low
GD006   the month-to-date list cost stays under every threshold of the declared monthly budget
======  ================================================================================================

An input a check needs and the caller did not give, or a read the workspace refused, is ``unknown``: reported with what
is missing, never counted as a pass. This module only reads; :class:`SdkWorkspace` adapts a Databricks
``WorkspaceClient`` and tests use an in-memory fake.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, Protocol

from bricksmith.dab import genie_grants
from bricksmith.dab.genie_quality import PASS, RemoteSpace, SdkGenieQuality, latest_run
from bricksmith.dab.genie_usage import parse_time
from bricksmith.monitor.genie_cost import BUDGET_USED, GenieBudget, cost_measurements, daily_rows

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path

    from bricksmith.context import ExecutionContext
    from bricksmith.dab.model import GenieSpaceResource

CODES: Final = ("GD001", "GD002", "GD003", "GD004", "GD005", "GD006")
RUN_STAMP: Final = "%Y%m%dT%H%M%SZ"
RUNNING: Final = "RUNNING"


class Status(StrEnum):
    """The answer of one check."""

    OK = "ok"
    FAILED = "failed"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Check:
    """One check: its stable code, the status and a one-line detail."""

    code: str
    status: Status
    detail: str

    def to_dict(self) -> dict[str, str]:
        """Return the JSON shape."""
        return {"code": self.code, "detail": self.detail, "status": self.status.value}

    def text(self) -> str:
        """Return the check as one line."""
        return f"  {self.code} {self.status.value}: {self.detail}"


@dataclass(frozen=True)
class Thresholds:
    """The limits GD004 and GD005 judge against; every one is a command-line flag."""

    max_benchmark_days: float = 14.0
    min_pass_rate: float = 0.8
    max_error_rate: float = 0.1
    window_days: float = 7.0


class Workspace(Protocol):
    """What the doctor reads from a workspace."""

    def spaces(self) -> list[RemoteSpace]:
        """Return the deployed spaces."""
        ...

    def warehouse_state(self, warehouse_id: str) -> str | None:
        """Return the warehouse's state (``RUNNING``, ``STOPPED``, ...), or ``None`` when it cannot be read."""
        ...


@dataclass(frozen=True)
class Inputs:
    """What the caller could supply beyond the workspace; an absent input makes its check ``unknown``."""

    grants: genie_grants.Grants | None = None
    history: Path | None = None
    messages: Sequence[Mapping[str, Any]] | None = None
    cost: Sequence[Mapping[str, Any]] | None = None
    budgets: Sequence[GenieBudget] = ()


def _unknown(code: str, why: str) -> Check:
    return Check(code, Status.UNKNOWN, why)


def _reachable(workspace: Workspace, resource: GenieSpaceResource, space_id: str | None) -> tuple[Check, str]:
    """Return GD001 and the resolved deployed id (empty when it did not resolve)."""
    try:
        deployed = workspace.spaces()
    except Exception as error:  # noqa: BLE001 - a refused or failed read is the finding, whatever its type
        return Check("GD001", Status.FAILED, f"the deployed agents cannot be listed: {error}"), ""
    if space_id:
        found = [space for space in deployed if space.id == space_id]
        if not found:
            return Check("GD001", Status.FAILED, f"no deployed agent has the id {space_id}"), ""
        return Check("GD001", Status.OK, f"{space_id} is deployed as {found[0].title!r}"), space_id
    found = [space for space in deployed if space.title == resource.title]
    if not found:
        return Check("GD001", Status.FAILED, f"no deployed agent is titled {resource.title!r}"), ""
    if len(found) > 1:
        ids = ", ".join(sorted(space.id for space in found))
        return Check("GD001", Status.FAILED, f"{len(found)} deployed agents are titled {resource.title!r}: {ids}"), ""
    return Check("GD001", Status.OK, f"{found[0].id} is deployed as {resource.title!r}"), found[0].id


def _warehouse(workspace: Workspace, warehouse_id: str) -> Check:
    if "${" in warehouse_id:
        return _unknown("GD002", "the warehouse id is a bundle variable reference; not read")
    state = workspace.warehouse_state(warehouse_id)
    if state is None:
        return _unknown("GD002", f"warehouse {warehouse_id} could not be read")
    if state == RUNNING:
        return Check("GD002", Status.OK, f"warehouse {warehouse_id} is {state}")
    return Check("GD002", Status.FAILED, f"warehouse {warehouse_id} is {state}, not {RUNNING}")


def _grants(resource: GenieSpaceResource, grants: genie_grants.Grants | None) -> Check:
    if grants is None:
        return _unknown("GD003", "no grants reader was given")
    (found,) = genie_grants.check_grants([resource], grants)
    if found.findings:
        return Check("GD003", Status.FAILED, "; ".join(item.text().strip() for item in found.findings))
    if found.unchecked:
        return _unknown("GD003", f"{len(found.unchecked)} grant(s) could not be read")
    if not found.consumers:
        return _unknown("GD003", "no consumer is declared, so no grant is required")
    return Check("GD003", Status.OK, f"{len(found.consumers)} consumer(s) hold what the agent needs")


def _run_time(path: Path) -> datetime | None:
    try:
        return datetime.strptime(path.name.split("-", 1)[0], RUN_STAMP).replace(tzinfo=UTC)
    except ValueError:
        return None


def _benchmark(history: Path | None, limits: Thresholds, now: datetime) -> Check:
    if history is None:
        return _unknown("GD004", "no benchmark history was given")
    path = latest_run(history)
    if path is None:
        return _unknown("GD004", f"no finished benchmark run is stored under {history}")
    ran = _run_time(path)
    verdicts = dict(json.loads(path.read_text(encoding="utf-8")).get("verdicts") or {})
    if ran is None or not verdicts:
        return _unknown("GD004", f"{path.name} carries no run time or no verdicts")
    age = (now - ran).total_seconds() / 86400
    rate = sum(1 for verdict in verdicts.values() if verdict == PASS) / len(verdicts)
    detail = f"last run {age:.1f} day(s) ago passes {rate:.0%} of {len(verdicts)} question(s)"
    problems = []
    if age > limits.max_benchmark_days:
        problems.append(f"older than {limits.max_benchmark_days:g} day(s)")
    if rate < limits.min_pass_rate:
        problems.append(f"below the pass rate {limits.min_pass_rate:.0%}")
    return Check(
        "GD004", Status.FAILED if problems else Status.OK, f"{detail}; {', '.join(problems)}" if problems else detail
    )


def _flag(value: object) -> bool:
    return value is True or str(value).strip().lower() in ("true", "1")


def _errors(rows: Sequence[Mapping[str, Any]] | None, space_id: str, limits: Thresholds, now: datetime) -> Check:
    if rows is None:
        return _unknown("GD005", "no messages table rows were given")
    since = now - timedelta(days=limits.window_days)
    recent = [row for row in rows if str(row.get("space_id") or "") == space_id]
    recent = [row for row in recent if (parse_time(row.get("created_at")) or since) >= since]
    if not recent:
        return _unknown("GD005", f"no message of {space_id} in the last {limits.window_days:g} day(s)")
    failed = sum(1 for row in recent if _flag(row.get("failed")))
    rate = failed / len(recent)
    detail = f"{failed} of {len(recent)} message(s) failed ({rate:.0%}) in the last {limits.window_days:g} day(s)"
    if rate > limits.max_error_rate:
        return Check("GD005", Status.FAILED, f"{detail}; above {limits.max_error_rate:.0%}")
    return Check("GD005", Status.OK, detail)


def _budget(inputs: Inputs, space_id: str, now: datetime) -> Check:
    budget = next((item for item in inputs.budgets if item.agent == space_id), None)
    if budget is None:
        return _unknown("GD006", f"no budget is declared for {space_id}")
    if inputs.cost is None:
        return _unknown("GD006", "no agent cost rows were given")
    month = now.strftime("%Y-%m")
    daily = daily_rows(inputs.cost, inputs.messages or (), month=month)
    used = next(
        (m for m in cost_measurements(daily, [budget]) if m.metric == BUDGET_USED and m.subject == space_id), None
    )
    if used is None or used.value is None:
        return _unknown("GD006", f"no cost row of {space_id} in {month}")
    crossed = [item for item in budget.thresholds if used.value >= item]
    detail = f"{used.value:.0%} of the {month} budget {budget.monthly:g} used"
    if crossed:
        return Check("GD006", Status.FAILED, f"{detail}; crossed the {crossed[-1]:.0%} threshold")
    return Check("GD006", Status.OK, detail)


def diagnose(  # noqa: PLR0913 - the resource, the workspace, the inputs, the limits and the clock are all injected
    resource: GenieSpaceResource,
    workspace: Workspace,
    inputs: Inputs,
    *,
    space_id: str | None = None,
    limits: Thresholds | None = None,
    now: datetime | None = None,
) -> tuple[Check, ...]:
    """Return GD001-GD006 for ``resource``; a check that needs the deployed id is ``unknown`` when GD001 failed."""
    limits = limits or Thresholds()
    now = now or datetime.now(UTC)
    reach, deployed = _reachable(workspace, resource, space_id)
    skipped = _unknown("GD005", "the agent did not resolve (GD001)")
    errors = _errors(inputs.messages, deployed, limits, now) if deployed else skipped
    budget = _budget(inputs, deployed, now) if deployed else _unknown("GD006", "the agent did not resolve (GD001)")
    return (
        reach,
        _warehouse(workspace, resource.warehouse_id),
        _grants(resource, inputs.grants),
        _benchmark(inputs.history, limits, now),
        errors,
        budget,
    )


def failed(checks: Iterable[Check]) -> bool:
    """Whether any check failed (an ``unknown`` never fails the pass, and is never counted as ok either)."""
    return any(check.status is Status.FAILED for check in checks)


class SdkWorkspace:
    """:class:`Workspace` over a Databricks SDK ``WorkspaceClient``; a warehouse read failure is ``None``."""

    def __init__(self, client: Any) -> None:  # noqa: ANN401 - a WorkspaceClient or a fake
        """Wrap ``client``."""
        self.client = client
        self._quality = SdkGenieQuality(client)

    def spaces(self) -> list[RemoteSpace]:
        """Return the deployed spaces."""
        return self._quality.spaces()

    def warehouse_state(self, warehouse_id: str) -> str | None:
        """Read the warehouse's state as plain text."""
        try:
            raw = self.client.warehouses.get(warehouse_id)
        except Exception:  # noqa: BLE001 - every read failure is an unproven answer, never a pass or a block
            return None
        state = raw.get("state") if isinstance(raw, dict) else getattr(raw, "state", None)
        return None if state is None else str(getattr(state, "value", state))


def connect(context: ExecutionContext) -> tuple[Workspace, genie_grants.Grants]:
    """Build the SDK-backed reader and grants reader for ``context`` (the ``sdk`` extra is imported here)."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration loaded where used

    client = Clients(context).workspace()
    return SdkWorkspace(client), genie_grants.SdkGrants(client)


__all__ = [
    "CODES",
    "Check",
    "Inputs",
    "SdkWorkspace",
    "Status",
    "Thresholds",
    "Workspace",
    "connect",
    "diagnose",
    "failed",
]

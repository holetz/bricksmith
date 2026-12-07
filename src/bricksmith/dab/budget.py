"""Check that each job's run-as identity may use the budget policy the job declares.

:func:`check_jobs` asks a :class:`BudgetPolicies` port, per job that declares a policy, whether its run-as identity
(the deploying caller when the job has none) may use it. A denial fails ``bundle plan`` instead of the later deploy;
an answer the port cannot give is ``unknown`` and is reported, never counted as a pass. This module only reads.
:class:`SdkBudgetPolicies` adapts a Databricks ``WorkspaceClient``; tests use an in-memory fake.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, Protocol

from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Iterable

    from bricksmith.context import ExecutionContext
    from bricksmith.dab.model import JobResource

CALLER: Final = "(deploying identity)"
_USABLE: Final = frozenset({"CAN_USE", "CAN_MANAGE"})


class Access(StrEnum):
    """What the workspace says about one identity and one policy."""

    ALLOWED = "allowed"
    DENIED = "denied"
    UNKNOWN = "unknown"


class BudgetPolicies(Protocol):
    """What the check needs from a workspace."""

    def access(self, policy_id: str, identity: str) -> Access:
        """Whether ``identity`` (empty: the calling identity) may use ``policy_id``."""
        ...


@dataclass(frozen=True)
class BudgetCheck:
    """The answer for one job that declares a budget policy."""

    job: str
    policy: str
    identity: str
    access: Access

    def to_dict(self) -> dict[str, str]:
        """Return the check as JSON-able fields."""
        return {"access": str(self.access), "identity": self.identity, "job": self.job, "policy": self.policy}


def run_identity(job: JobResource) -> str:
    """Return the job's run-as user or service principal; empty when it runs as the deploying caller."""
    if job.run_as is None:
        return ""
    return job.run_as.user or job.run_as.service_principal


def check_jobs(jobs: Iterable[JobResource], port: BudgetPolicies) -> tuple[BudgetCheck, ...]:
    """Ask the port about every job that declares a policy, in job order."""
    return tuple(
        BudgetCheck(
            job.key,
            job.budget_policy_id,
            run_identity(job) or CALLER,
            port.access(job.budget_policy_id, run_identity(job)),
        )
        for job in jobs
        if job.budget_policy_id
    )


def enforce(checks: Iterable[BudgetCheck]) -> list[str]:
    """Raise when any identity is denied; return one warning per answer the workspace could not give."""
    found = tuple(checks)
    denied = [c for c in found if c.access is Access.DENIED]
    if denied:
        names = "; ".join(f"job {c.job}: {c.identity} cannot use budget policy {c.policy}" for c in denied)
        msg = f"{names}; grant it CAN_USE on the policy, then plan again"
        raise ValidationError(msg)
    return [
        f"warning: could not confirm that {c.identity} may use budget policy {c.policy} (job {c.job})"
        for c in found
        if c.access is Access.UNKNOWN
    ]


class SdkBudgetPolicies:
    """:class:`BudgetPolicies` over a Databricks SDK ``WorkspaceClient``; any unreadable answer is ``unknown``."""

    def __init__(self, client: Any) -> None:  # noqa: ANN401 - a WorkspaceClient or a fake
        """Wrap ``client``."""
        self.client = client

    def _caller(self) -> str:
        me = self.client.current_user.me()
        return str(getattr(me, "user_name", "") or "")

    def access(self, policy_id: str, identity: str) -> Access:
        """Read the policy's access-control list and look for a direct grant to ``identity``."""
        try:
            who = identity or self._caller()
            document = self.client.api_client.do("GET", f"/api/2.0/permissions/budget-policies/{policy_id}")
            entries = document.get("access_control_list") or []
        except Exception:  # noqa: BLE001 - every read failure is an unproven answer, never a pass or a block
            return Access.UNKNOWN
        if not who or not isinstance(entries, list):
            return Access.UNKNOWN
        grouped = False
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            if entry.get("group_name"):
                grouped = True
            names = {entry.get("user_name"), entry.get("service_principal_name")}
            if who in names and any(p.get("permission_level") in _USABLE for p in entry.get("all_permissions") or []):
                return Access.ALLOWED
        return Access.UNKNOWN if grouped else Access.DENIED


def connect(context: ExecutionContext) -> BudgetPolicies:
    """Build the SDK-backed port for ``context`` (the ``sdk`` extra is imported here)."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration loaded where used

    return SdkBudgetPolicies(Clients(context).workspace())

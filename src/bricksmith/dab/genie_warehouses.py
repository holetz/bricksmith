"""Check that the warehouses declared Genie spaces run on carry the declared tags and budget policy.

:func:`check_warehouses` reads each distinct warehouse of the target's Genie spaces once through a
:class:`WarehouseReader` and compares it with ``[bundle.genie_warehouses]``. A missing or different tag, or a different
budget policy, is a failure; a warehouse the reader cannot read, a policy the warehouse does not report and an id that
is still a bundle variable reference are ``unknown``: reported, never counted as a pass. This module only reads.
:class:`SdkWarehouses` adapts a Databricks ``WorkspaceClient``; tests use an in-memory fake.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from bricksmith.context import ExecutionContext
    from bricksmith.dab.model import GenieSpaceResource
    from bricksmith.dab.spec import GenieWarehouseSpec


class Status(StrEnum):
    """The answer for one warehouse."""

    OK = "ok"
    FAILED = "failed"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class WarehouseState:
    """What the workspace reports about one warehouse; ``budget_policy`` is ``None`` when it reports none."""

    tags: Mapping[str, str] = field(default_factory=dict)
    budget_policy: str | None = None


class WarehouseReader(Protocol):
    """What the check needs from a workspace."""

    def read(self, warehouse_id: str) -> WarehouseState | None:
        """Return the warehouse's state, or ``None`` when it cannot be read."""
        ...


@dataclass(frozen=True)
class WarehouseCheck:
    """The answer for one warehouse: its spaces, the failures and what could not be confirmed."""

    warehouse: str
    spaces: tuple[str, ...]
    findings: tuple[str, ...] = ()
    unknown: tuple[str, ...] = ()

    @property
    def status(self) -> Status:
        """``failed`` with any finding, else ``unknown`` with anything unconfirmed, else ``ok``."""
        if self.findings:
            return Status.FAILED
        return Status.UNKNOWN if self.unknown else Status.OK

    def to_dict(self) -> dict[str, Any]:
        """Return the check as JSON-able fields."""
        return {
            "findings": list(self.findings),
            "spaces": list(self.spaces),
            "status": str(self.status),
            "unknown": list(self.unknown),
            "warehouse": self.warehouse,
        }

    def text(self) -> str:
        """Return one line for the warehouse and one per finding or unconfirmed item."""
        lines = [f"warehouse {self.warehouse} ({', '.join(self.spaces)}): {self.status}"]
        lines += [f"  - {item}" for item in self.findings]
        lines += [f"  ? {item}" for item in self.unknown]
        return "\n".join(lines)


def _compare(state: WarehouseState, declared: GenieWarehouseSpec) -> tuple[list[str], list[str]]:
    findings: list[str] = []
    unknown: list[str] = []
    for key, wanted in sorted(declared.tags.items()):
        found = state.tags.get(key)
        if found is None:
            findings.append(f"tag {key} is missing (declared {wanted!r})")
        elif found != wanted:
            findings.append(f"tag {key} is {found!r}, declared {wanted!r}")
    if declared.budget_policy:
        if state.budget_policy is None:
            unknown.append(f"the warehouse reports no budget policy; could not confirm {declared.budget_policy}")
        elif state.budget_policy != declared.budget_policy:
            shown = state.budget_policy or "none"
            findings.append(f"budget policy is {shown}, declared {declared.budget_policy}")
    return findings, unknown


def check_warehouses(
    spaces: Iterable[GenieSpaceResource], declared: GenieWarehouseSpec, reader: WarehouseReader
) -> tuple[WarehouseCheck, ...]:
    """Read each distinct warehouse of ``spaces`` once and compare it with ``declared``, in warehouse order."""
    owners: dict[str, list[str]] = {}
    for space in spaces:
        owners.setdefault(space.warehouse_id, []).append(space.key)
    checks: list[WarehouseCheck] = []
    for warehouse, keys in sorted(owners.items()):
        named = tuple(sorted(keys))
        if "${" in warehouse:
            checks.append(WarehouseCheck(warehouse, named, unknown=("a bundle variable reference; not read",)))
            continue
        state = reader.read(warehouse)
        if state is None:
            checks.append(WarehouseCheck(warehouse, named, unknown=("the warehouse could not be read",)))
            continue
        findings, unknown = _compare(state, declared)
        checks.append(WarehouseCheck(warehouse, named, tuple(findings), tuple(unknown)))
    return tuple(checks)


def _value(raw: object, name: str) -> Any:  # noqa: ANN401 - SDK objects or mappings
    return raw.get(name) if isinstance(raw, dict) else getattr(raw, name, None)


class SdkWarehouses:
    """:class:`WarehouseReader` over a Databricks SDK ``WorkspaceClient``; any read failure is ``None``."""

    def __init__(self, client: Any) -> None:  # noqa: ANN401 - a WorkspaceClient or a fake
        """Wrap ``client``."""
        self.client = client

    def read(self, warehouse_id: str) -> WarehouseState | None:
        """Read the warehouse's custom tags and, when the payload carries one, its budget policy."""
        try:
            raw = self.client.warehouses.get(warehouse_id)
        except Exception:  # noqa: BLE001 - every read failure is an unproven answer, never a pass or a block
            return None
        tags = {}
        for item in _value(_value(raw, "tags"), "custom_tags") or []:
            key = _value(item, "key")
            if key:
                tags[str(key)] = str(_value(item, "value") or "")
        policy = _value(raw, "effective_budget_policy_id") or _value(raw, "budget_policy_id")
        return WarehouseState(tags, None if policy is None else str(policy))


def connect(context: ExecutionContext) -> WarehouseReader:
    """Build the SDK-backed reader for ``context`` (the ``sdk`` extra is imported here)."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration loaded where used

    return SdkWarehouses(Clients(context).workspace())


__all__ = [
    "SdkWarehouses",
    "Status",
    "WarehouseCheck",
    "WarehouseReader",
    "WarehouseState",
    "check_warehouses",
    "connect",
]

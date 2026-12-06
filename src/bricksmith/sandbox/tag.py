"""The owner tag every write to the sandbox target carries: who wrote it, for which change, and until when."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

from bricksmith.errors import ConfigError
from bricksmith.sandbox.config import load_sandbox

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from bricksmith.context import ExecutionContext

PROPERTY_PREFIX = "bricksmith.sandbox."
FIELDS = ("owner", "change", "expires")


@dataclass(frozen=True)
class SandboxTag:
    """Owner, change and expiry date of a sandbox write."""

    owner: str
    change: str
    expires: date

    def to_dict(self) -> dict[str, str]:
        """Return the facts keyed by field name, the expiry as an ISO date."""
        return {"owner": self.owner, "change": self.change, "expires": self.expires.isoformat()}

    def properties(self) -> dict[str, str]:
        """Return the table properties that hold the tag."""
        return {PROPERTY_PREFIX + name: value for name, value in self.to_dict().items()}

    @classmethod
    def from_mapping(cls, data: Mapping[str, object]) -> SandboxTag | None:
        """Build from :meth:`to_dict` output; ``None`` without an owner or with an expiry that is not an ISO date."""
        owner, expires = data.get("owner"), data.get("expires")
        if not isinstance(owner, str) or not owner or not isinstance(expires, str):
            return None
        try:
            day = date.fromisoformat(expires)
        except ValueError:
            return None
        return cls(owner, str(data.get("change", "")), day)

    @classmethod
    def from_properties(cls, properties: Mapping[str, object]) -> SandboxTag | None:
        """Read the tag from table properties; ``None`` when the object is untagged or the tag is invalid."""
        return cls.from_mapping({n: properties.get(PROPERTY_PREFIX + n) for n in FIELDS})


def today_utc() -> date:
    """Return today's date in UTC, the clock tags and the sweep share."""
    return datetime.now(UTC).date()


def sandbox_tag(
    project_root: Path | str,
    execution: ExecutionContext,
    *,
    revision: str = "",
    today: date | None = None,
) -> SandboxTag | None:
    """Return the tag for a run of ``execution`` in ``project_root``, or ``None`` outside the sandbox target.

    The owner is the ``{user}`` naming value (``BRICKSMITH_USER``) and is required; the change is the ``{branch}``
    value, else ``revision``, else ``unknown``. The tag expires ``ttl_days`` after ``today`` (default: today, UTC).
    """
    config = load_sandbox(project_root)
    if config is None or execution.bundle_target != config.target:
        return None
    owner = execution.naming.get("user", "").strip()
    if not owner:
        msg = f"writes to the sandbox target {config.target!r} need an owner; set BRICKSMITH_USER"
        raise ConfigError(msg)
    change = execution.naming.get("branch", "").strip() or revision or "unknown"
    return SandboxTag(owner, change, (today or today_utc()) + timedelta(days=config.ttl_days))

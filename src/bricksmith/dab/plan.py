"""Read a Databricks CLI bundle plan (``bundle plan -o json``) as a per-resource diff.

The CLI computes the plan; this module only parses ``plan.<resources.type.key>.action``, renders the keys and
actions (never the resource state, which carries workspace paths and user names), applies the destroy policy
and signs the remote state a plan was computed against so a later apply can detect that it changed.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Final, Literal

from bricksmith.errors import StalePlanError, ValidationError

#: CLI action -> diff symbol. ``skip`` is a resource with nothing to do.
SYMBOLS: Final[dict[str, str]] = {
    "create": "+",
    "update": "~",
    "update_id": "~",
    "resize": "~",
    "delete": "-",
    "recreate": "-/+",
    "skip": "=",
}
DESTRUCTIVE: Final = frozenset({"delete", "recreate"})
OnDestroy = Literal["fail", "warn", "allow"]
ON_DESTROY_CHOICES: Final = ("fail", "warn", "allow")
SIGNED_FIELDS: Final = ("action", "remote_state", "changes")


@dataclass(frozen=True)
class ResourceChange:
    """One resource of a plan: its key, the CLI action and a signature of its remote side."""

    key: str
    action: str
    signature: str

    @property
    def symbol(self) -> str:
        """The diff symbol; ``?`` for an action this version does not know."""
        return SYMBOLS.get(self.action, "?")

    @property
    def destructive(self) -> bool:
        """Whether applying removes the resource, now or by recreating it."""
        return self.action in DESTRUCTIVE


@dataclass(frozen=True)
class BundlePlan:
    """A parsed plan: resource changes sorted by key."""

    changes: tuple[ResourceChange, ...]
    version: int | None = None

    @property
    def counts(self) -> dict[str, int]:
        """Number of resources per action."""
        counts: dict[str, int] = {}
        for change in self.changes:
            counts[change.action] = counts.get(change.action, 0) + 1
        return dict(sorted(counts.items()))

    @property
    def destructive(self) -> tuple[ResourceChange, ...]:
        """The resources a deploy would delete or recreate."""
        return tuple(change for change in self.changes if change.destructive)

    @property
    def signatures(self) -> dict[str, str]:
        """Signature per resource key."""
        return {change.key: change.signature for change in self.changes}

    def to_dict(self) -> dict[str, object]:
        """Return the state-free machine-readable form."""
        return {
            "counts": self.counts,
            "destructive": [change.key for change in self.destructive],
            "resources": [{"action": c.action, "key": c.key, "symbol": c.symbol} for c in self.changes],
            "version": self.version,
        }


def _signature(entry: dict[str, Any]) -> str:
    material = {name: entry[name] for name in SIGNED_FIELDS if name in entry}
    return hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def parse_plan(document: object) -> BundlePlan:
    """Parse the CLI's plan JSON object; an unexpected shape is a validation error, never an empty diff."""
    if not isinstance(document, dict) or not isinstance(document.get("plan"), dict):
        msg = "unexpected bundle plan shape: expected an object with a 'plan' object (from `bundle plan -o json`)"
        raise ValidationError(msg)
    changes: list[ResourceChange] = []
    for key, entry in sorted(document["plan"].items()):
        if not isinstance(entry, dict) or not isinstance(entry.get("action"), str):
            msg = f"unexpected bundle plan shape: resource {key!r} has no string 'action'"
            raise ValidationError(msg)
        changes.append(ResourceChange(key=key, action=entry["action"], signature=_signature(entry)))
    version = document.get("plan_version")
    return BundlePlan(changes=tuple(changes), version=version if isinstance(version, int) else None)


def render(plan: BundlePlan) -> str:
    """Return the diff: one line per resource that changes, then the counts."""
    lines = [f"{c.symbol:>3} {c.key}  ({c.action})" for c in plan.changes if c.action != "skip"]
    counts = ", ".join(f"{n} {action}" for action, n in plan.counts.items()) or "no resources"
    lines.append(f"plan: {counts}")
    return "\n".join(lines)


def check_destroy(plan: BundlePlan, policy: OnDestroy) -> str | None:
    """Apply the destroy policy: raise under ``fail``, return a warning under ``warn``, else ``None``."""
    risky = plan.destructive
    if not risky or policy == "allow":
        return None
    names = ", ".join(f"{c.key} ({c.action})" for c in risky)
    if policy == "warn":
        return f"warning: the plan deletes or recreates {names}"
    msg = f"the plan deletes or recreates {names}; review it, then pass --on-destroy warn or allow to proceed"
    raise ValidationError(msg)


def check_fresh(saved: BundlePlan, current: BundlePlan) -> None:
    """Raise :class:`StalePlanError` when any resource's action or remote state differs from the saved plan."""
    old, new = saved.signatures, current.signatures
    differing = sorted({key for key in old.keys() | new.keys() if old.get(key) != new.get(key)})
    if differing:
        msg = f"the remote state changed since the plan was saved ({', '.join(differing)}); plan again and review"
        raise StalePlanError(msg)

"""Pure governance data model: desired controls, live state and audit states."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

TAG = "tag"
COLUMN_TAG = "column_tag"
GRANT = "grant"
COMMENT = "comment"
PROPERTY = "property"
MASK = "mask"
ROW_FILTER = "row_filter"
CONTROL_KINDS = (TAG, COLUMN_TAG, GRANT, COMMENT, PROPERTY, MASK, ROW_FILTER)
RESOURCE_KINDS = ("table", "view", "schema", "catalog")

DESIRED = "desired"
APPLIED = "applied"
VERIFIED = "verified"
UNAVAILABLE = "unavailable"
STATES = (DESIRED, APPLIED, VERIFIED, UNAVAILABLE)

TABLES_ONLY = "column masks and row filters apply to tables only"


@dataclass(frozen=True)
class Control:
    """One desired control on one resource.

    ``key`` is the tag or property name, ``column:tag`` for a column tag, or ``principal:PRIVILEGE``.
    """

    resource: str
    kind: str
    key: str
    value: str = ""
    source: str = "declared"

    @property
    def id(self) -> str:
        """Stable identifier, independent of values."""
        return f"{self.kind}:{self.resource}:{self.key}"

    def to_dict(self) -> dict[str, str]:
        """Return the JSON form."""
        return {"id": self.id, "kind": self.kind, "resource": self.resource, "key": self.key, "value": self.value,
                "source": self.source}  # fmt: skip


@dataclass(frozen=True)
class ResolvedResource:
    """A declared resource after environment resolution."""

    name: str
    kind: str
    managed: bool
    classification: str  # a category or "unclassified"
    owner: str = ""
    retention: str = ""


@dataclass(frozen=True)
class DesiredState:
    """Resolved resources and the controls desired on the managed ones."""

    resources: tuple[ResolvedResource, ...]
    controls: tuple[Control, ...]

    def managed(self) -> tuple[ResolvedResource, ...]:
        """Resources governed by bricksmith."""
        return tuple(r for r in self.resources if r.managed)


@dataclass(frozen=True)
class LiveResource:
    """What the platform reports for one resource; ``unreadable`` maps a section to a redacted reason.

    ``column_tags`` maps ``column:tag`` to the tag value; ``mask_values`` maps a masked column to its
    normalised ``function(columns)`` and ``row_filter_value`` is the filter's, empty when none.
    """

    exists: bool = True
    tags: dict[str, str] = field(default_factory=dict)
    grants: frozenset[tuple[str, str]] = frozenset()
    comment: str | None = None
    column_tags: dict[str, str] = field(default_factory=dict)
    properties: dict[str, str] = field(default_factory=dict)
    masks: tuple[str, ...] = ()
    row_filters: tuple[str, ...] = ()
    mask_values: dict[str, str] = field(default_factory=dict)
    row_filter_value: str = ""
    unreadable: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form."""
        return {
            "exists": self.exists,
            "tags": dict(sorted(self.tags.items())),
            "column_tags": dict(sorted(self.column_tags.items())),
            "grants": sorted([p, a] for p, a in self.grants),
            "comment": self.comment,
            "properties": dict(sorted(self.properties.items())),
            "masks": list(self.masks),
            "row_filters": list(self.row_filters),
            "mask_values": dict(sorted(self.mask_values.items())),
            "row_filter_value": self.row_filter_value,
            "unreadable": dict(sorted(self.unreadable.items())),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LiveResource:
        """Rebuild from the JSON form."""
        return cls(
            exists=bool(data.get("exists", True)),
            tags=dict(data.get("tags", {})),
            grants=frozenset((str(p), str(a)) for p, a in data.get("grants", [])),
            comment=data.get("comment"),
            column_tags=dict(data.get("column_tags", {})),
            properties=dict(data.get("properties", {})),
            masks=tuple(data.get("masks", ())),
            row_filters=tuple(data.get("row_filters", ())),
            mask_values=dict(data.get("mask_values", {})),
            row_filter_value=str(data.get("row_filter_value", "")),
            unreadable=dict(data.get("unreadable", {})),
        )

"""Publish a staged run: swap a group of consumed tables to their staging tables together, or undo every swap.

See :mod:`bricksmith.publish.plan` for groups and the publish record, and ``docs/how-to/publishing.md``.
"""

from bricksmith.publish.plan import (
    ALL,
    PUBLISH,
    Destination,
    DestinationRecord,
    PublishPlan,
    PublishRecord,
    build_publish_plan,
    load_groups,
    load_min_retention_days,
    parse_groups,
)
from bricksmith.publish.swap import Publisher, publish, rollback

__all__ = [
    "ALL",
    "PUBLISH",
    "Destination",
    "DestinationRecord",
    "PublishPlan",
    "PublishRecord",
    "Publisher",
    "build_publish_plan",
    "load_groups",
    "load_min_retention_days",
    "parse_groups",
    "publish",
    "rollback",
]

"""Publish a staged run: swap a group of consumed tables to their staging tables together, or undo every swap.

See :mod:`bricksmith.publish.plan` for groups and the publish record, and ``docs/how-to/publishing.md``.
"""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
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

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "ALL": ".plan",
        "Destination": ".plan",
        "DestinationRecord": ".plan",
        "PUBLISH": ".plan",
        "PublishPlan": ".plan",
        "PublishRecord": ".plan",
        "Publisher": ".swap",
        "build_publish_plan": ".plan",
        "load_groups": ".plan",
        "load_min_retention_days": ".plan",
        "parse_groups": ".plan",
        "publish": ".swap",
        "rollback": ".swap",
    },
)

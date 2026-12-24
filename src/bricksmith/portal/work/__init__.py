"""Read and act on the project's quenching spec store through its management contract."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.portal.work.cli import QuenchingCliSource, resolve_launcher
    from bricksmith.portal.work.factory import open_work_source
    from bricksmith.portal.work.gitstore import GitStoreSource
    from bricksmith.portal.work.models import (
        ActivityEvent,
        Deliveries,
        Delivery,
        Epic,
        EpicMember,
        Progress,
        Schedule,
        ScheduleNode,
        SpecDetail,
        SpecSummary,
        Task,
        WaitingItem,
        WriteResult,
    )
    from bricksmith.portal.work.source import WorkConflictError, WorkError, WorkSource

__all__ = [
    "ActivityEvent",
    "Deliveries",
    "Delivery",
    "Epic",
    "EpicMember",
    "GitStoreSource",
    "Progress",
    "QuenchingCliSource",
    "Schedule",
    "ScheduleNode",
    "SpecDetail",
    "SpecSummary",
    "Task",
    "WaitingItem",
    "WorkConflictError",
    "WorkError",
    "WorkSource",
    "WriteResult",
    "open_work_source",
    "resolve_launcher",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "ActivityEvent": ".models",
        "Deliveries": ".models",
        "Delivery": ".models",
        "Epic": ".models",
        "EpicMember": ".models",
        "GitStoreSource": ".gitstore",
        "Progress": ".models",
        "QuenchingCliSource": ".cli",
        "Schedule": ".models",
        "ScheduleNode": ".models",
        "SpecDetail": ".models",
        "SpecSummary": ".models",
        "Task": ".models",
        "WaitingItem": ".models",
        "WorkConflictError": ".source",
        "WorkError": ".source",
        "WorkSource": ".source",
        "WriteResult": ".models",
        "open_work_source": ".factory",
        "resolve_launcher": ".cli",
    },
)

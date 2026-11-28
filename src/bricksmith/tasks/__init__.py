"""Task declaration API. Discovery lives in ``bricksmith.tasks.discovery`` and is loaded on demand."""

from bricksmith.tasks.base import BUILTIN_BASES, Task
from bricksmith.tasks.declaration import (
    READ_METHODS,
    TaskDeclaration,
    TaskReads,
    make_declaration,
    variant_key,
)
from bricksmith.tasks.tables import (
    AppendTable,
    MaterializedView,
    MergeTable,
    MetricView,
    OverwriteTable,
    Scd2Table,
    SliceTable,
    SqlFunction,
    StaticTable,
    Table,
    View,
)

__all__ = [
    "BUILTIN_BASES",
    "READ_METHODS",
    "AppendTable",
    "MaterializedView",
    "MergeTable",
    "MetricView",
    "OverwriteTable",
    "Scd2Table",
    "SliceTable",
    "SqlFunction",
    "StaticTable",
    "Table",
    "Task",
    "TaskDeclaration",
    "TaskReads",
    "View",
    "make_declaration",
    "variant_key",
]

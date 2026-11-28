"""Task declaration API. Discovery lives in ``bricksmith.tasks.discovery`` and is loaded on demand."""

from bricksmith.tasks.base import BUILTIN_BASES, Task
from bricksmith.tasks.declaration import (
    READ_METHODS,
    TaskDeclaration,
    TaskReads,
    make_declaration,
    variant_key,
)

__all__ = [
    "BUILTIN_BASES",
    "READ_METHODS",
    "Task",
    "TaskDeclaration",
    "TaskReads",
    "make_declaration",
    "variant_key",
]

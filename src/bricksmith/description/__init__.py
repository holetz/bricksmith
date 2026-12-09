"""A versioned, neutral project description that tools read without bricksmith's task classes."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.description.model import (
        DESCRIPTION_VERSION,
        FORMAT,
        SUPPORTED_VERSIONS,
        Column,
        DescribedEdge,
        DescribedJob,
        DescribedOutput,
        DescribedTask,
        ProjectDescription,
        load_description,
        parse_description,
    )
    from bricksmith.description.schema import description_schema

__all__ = [
    "DESCRIPTION_VERSION",
    "FORMAT",
    "SUPPORTED_VERSIONS",
    "Column",
    "DescribedEdge",
    "DescribedJob",
    "DescribedOutput",
    "DescribedTask",
    "ProjectDescription",
    "description_schema",
    "load_description",
    "parse_description",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "Column": ".model",
        "DESCRIPTION_VERSION": ".model",
        "DescribedEdge": ".model",
        "DescribedJob": ".model",
        "DescribedOutput": ".model",
        "DescribedTask": ".model",
        "FORMAT": ".model",
        "ProjectDescription": ".model",
        "SUPPORTED_VERSIONS": ".model",
        "description_schema": ".schema",
        "load_description": ".model",
        "parse_description": ".model",
    },
)

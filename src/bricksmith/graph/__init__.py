"""Dependency graph of discovered tasks: build, validate, serialize."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.graph.build import build_graph, load_graph
    from bricksmith.graph.model import GRAPH_VERSION, Edge, Output, TaskGraph, TaskNode

__all__ = ["GRAPH_VERSION", "Edge", "Output", "TaskGraph", "TaskNode", "build_graph", "load_graph"]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "Edge": ".model",
        "GRAPH_VERSION": ".model",
        "Output": ".model",
        "TaskGraph": ".model",
        "TaskNode": ".model",
        "build_graph": ".build",
        "load_graph": ".build",
    },
)

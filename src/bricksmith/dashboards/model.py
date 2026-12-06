"""The declaration of an AI/BI (Lakeview) dashboard as frozen dataclasses.

A project declares a :class:`Dashboard` in Python: datasets (SQL whose table names are ``{{logical}}`` placeholders
resolved per deploy target), widgets that read columns of those datasets, and pages that place the widgets on a grid.
Nothing here talks to a workspace or imports an optional dependency; :func:`bricksmith.dashboards.render.render`
turns the declaration into the ``.lvdash.json`` structure and checks it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

#: The aggregate functions a counter or chart can apply to a column.
AGGREGATES = ("SUM", "COUNT", "AVG", "MIN", "MAX")
#: The chart kinds the renderer knows.
CHART_KINDS = ("bar", "line")
#: The width of the canvas grid, in cells.
GRID_WIDTH = 6


@dataclass(frozen=True)
class Dataset:
    """A named query a widget reads.

    ``sql`` may hold ``{{logical}}`` placeholders. ``columns`` lists what the query selects; when empty they are
    inferred from a simple ``SELECT a, b AS c FROM ...`` list, and a ``*`` or an expression without an alias needs the
    explicit tuple.
    """

    name: str
    sql: str
    columns: tuple[str, ...] = ()
    display_name: str = ""


@dataclass(frozen=True)
class Filter:
    """A multi-select filter over one column."""

    dataset: str
    column: str
    name: str = ""


@dataclass(frozen=True)
class Counter:
    """One number: an aggregate over a column."""

    dataset: str
    column: str
    title: str
    aggregate: Literal["SUM", "COUNT", "AVG", "MIN", "MAX"] = "SUM"
    name: str = ""


@dataclass(frozen=True)
class Table:
    """The listed columns of a dataset, one row each."""

    dataset: str
    columns: tuple[str, ...]
    title: str
    name: str = ""


@dataclass(frozen=True)
class Chart:
    """A bar or line chart: ``x`` against one or more ``ys``, optionally aggregated."""

    dataset: str
    x: str
    ys: tuple[str, ...]
    title: str
    kind: Literal["bar", "line"] = "bar"
    aggregate: str = ""
    name: str = ""


@dataclass(frozen=True)
class Text:
    """A text box."""

    lines: tuple[str, ...]
    name: str = ""


Widget = Filter | Counter | Table | Chart | Text


@dataclass(frozen=True)
class Place:
    """A widget on the page grid: the cell of its top-left corner and its size in cells."""

    widget: Widget
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class Page:
    """A canvas page: an id, a title and the widgets placed on it."""

    name: str
    title: str
    items: tuple[Place, ...]


@dataclass(frozen=True)
class Dashboard:
    """Datasets and pages, the whole declaration."""

    datasets: tuple[Dataset, ...]
    pages: tuple[Page, ...]
    display_name: str = ""


__all__ = [
    "AGGREGATES",
    "CHART_KINDS",
    "GRID_WIDTH",
    "Chart",
    "Counter",
    "Dashboard",
    "Dataset",
    "Filter",
    "Page",
    "Place",
    "Table",
    "Text",
    "Widget",
]

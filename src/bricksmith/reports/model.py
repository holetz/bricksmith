"""The report model: tables and charts whose every column or series names the registry columns it comes from."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Column:
    """A table column; ``sources`` are the ``catalog.schema.table.column`` references it is computed from."""

    name: str
    sources: tuple[str, ...] = ()


@dataclass(frozen=True)
class Table:
    """A table block: one cell per column in each row."""

    title: str
    columns: tuple[Column, ...]
    rows: tuple[tuple[object, ...], ...] = ()


@dataclass(frozen=True)
class Series:
    """A named series of a chart; ``sources`` as in :class:`Column`."""

    name: str
    values: tuple[float, ...]
    sources: tuple[str, ...] = ()


@dataclass(frozen=True)
class Chart:
    """A bar or line chart: one value per label in every series; ``label_sources`` bind the labels."""

    title: str
    kind: Literal["bar", "line"]
    labels: tuple[str, ...]
    series: tuple[Series, ...]
    label_sources: tuple[str, ...] = ()


@dataclass(frozen=True)
class Report:
    """A titled report made of blocks, rendered in order."""

    title: str
    blocks: tuple[Table | Chart, ...] = ()

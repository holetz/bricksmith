"""Render a declared dashboard to the Lakeview definition, checking it on the way.

:func:`render` resolves the ``{{logical}}`` placeholders of every dataset through the names of the deploy target,
derives stable widget ids, and fails with a :class:`~bricksmith.errors.ValidationError` when a widget reads a column
its dataset does not select, a dataset or placeholder is unknown, ids repeat, or widgets leave the grid or overlap.
The result is plain JSON data and rendering twice gives the same bytes.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from bricksmith.dashboards.model import (
    AGGREGATES,
    CHART_KINDS,
    GRID_WIDTH,
    Chart,
    Counter,
    Dashboard,
    Dataset,
    Filter,
    Page,
    Place,
    Table,
    Text,
    Widget,
)
from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

#: The widget spec versions the renderer emits; a Lakeview format change shows up as a diff here.
LVDASH_VERSION = {"counter": 2, "filter": 2, "line": 3, "bar": 3, "table": 1}
_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_.]*)\s*\}\}")
_SELECT = re.compile(r"^\s*SELECT\s+(?P<list>.*?)\s+FROM\s", re.IGNORECASE | re.DOTALL)
_ALIAS = re.compile(r"\s+AS\s+(?P<alias>`[^`]+`|[A-Za-z_][A-Za-z0-9_]*)\s*$", re.IGNORECASE)
_PLAIN = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*\.)*(?P<column>`[^`]+`|[A-Za-z_][A-Za-z0-9_]*)$")


def _fail(message: str) -> ValidationError:
    return ValidationError(f"dashboard: {message}")


def _split_top_level(text: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    quote = ""
    current: list[str] = []
    for char in text:
        if quote:
            quote = "" if char == quote else quote
        elif char in "`'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
            continue
        current.append(char)
    parts.append("".join(current).strip())
    return parts


def select_columns(sql: str) -> tuple[str, ...]:
    """Return the columns a simple ``SELECT`` list yields: plain names and ``AS`` aliases."""
    match = _SELECT.match(sql)
    if not match:
        msg = "cannot infer the columns of this query; declare Dataset.columns"
        raise _fail(msg)
    columns: list[str] = []
    for item in _split_top_level(match.group("list")):
        alias = _ALIAS.search(item)
        plain = _PLAIN.match(item)
        raw = alias.group("alias") if alias else (plain.group("column") if plain else "")
        if not raw:
            msg = f"cannot infer a column name from `{item}`; give it an alias or declare Dataset.columns"
            raise _fail(msg)
        columns.append(raw.strip("`"))
    return tuple(columns)


def dataset_columns(dataset: Dataset) -> tuple[str, ...]:
    """Return the columns of ``dataset``: the declared tuple, else the inferred select list."""
    return dataset.columns or select_columns(dataset.sql)


def _resolve(names: Mapping[str, str] | Callable[[str], str]) -> Callable[[str], str]:
    if callable(names):
        return names

    def lookup(logical: str) -> str:
        try:
            return names[logical]
        except KeyError:
            msg = f"no physical name for the logical name `{logical}`; known: {', '.join(sorted(names)) or 'none'}"
            raise _fail(msg) from None

    return lookup


def resolve_sql(sql: str, names: Mapping[str, str] | Callable[[str], str]) -> str:
    """Return ``sql`` with every ``{{logical}}`` placeholder replaced by its physical name."""
    lookup = _resolve(names)
    return _PLACEHOLDER.sub(lambda m: lookup(m.group(1)), sql)


def placeholders(sql: str) -> tuple[str, ...]:
    """Return the logical names a query refers to, in order of first use."""
    return tuple(dict.fromkeys(_PLACEHOLDER.findall(sql)))


def reads(dashboard: Dashboard) -> tuple[str, ...]:
    """Return the logical names every dataset of ``dashboard`` reads, in order of first use and without duplicates."""
    return tuple(dict.fromkeys(name for dataset in dashboard.datasets for name in placeholders(dataset.sql)))


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _aggregate(function: str, column: str) -> dict[str, str]:
    if function.upper() not in AGGREGATES:
        msg = f"unknown aggregate `{function}`; use one of {', '.join(AGGREGATES)}"
        raise _fail(msg)
    return {"name": f"{function.lower()}({column})", "expression": f"{function.upper()}(`{column}`)"}


def _field(column: str) -> dict[str, str]:
    return {"name": column, "expression": f"`{column}`"}


def _frame(title: str) -> dict[str, Any]:
    return {"showTitle": True, "title": title}


def _widget(name: str, dataset: str, fields: list[dict[str, str]], spec: dict[str, Any], *, detail: bool) -> dict:
    return {
        "name": name,
        "queries": [
            {"name": "main_query", "query": {"datasetName": dataset, "fields": fields, "disaggregated": detail}}
        ],
        "spec": spec,
    }


def _filter(name: str, widget: Filter) -> dict[str, Any]:
    spec = {
        "version": LVDASH_VERSION["filter"],
        "widgetType": "filter-multi-select",
        "encodings": {
            "fields": [{"fieldName": widget.column, "displayName": widget.column, "queryName": "main_query"}]
        },
        "frame": _frame(widget.column),
    }
    return _widget(name, widget.dataset, [_field(widget.column)], spec, detail=False)


def _counter(name: str, widget: Counter) -> dict[str, Any]:
    fields = [_aggregate(widget.aggregate, widget.column)]
    spec = {
        "version": LVDASH_VERSION["counter"],
        "widgetType": "counter",
        "encodings": {"value": {"fieldName": fields[0]["name"], "displayName": widget.title}},
        "frame": _frame(widget.title),
    }
    return _widget(name, widget.dataset, fields, spec, detail=False)


def _table(name: str, widget: Table) -> dict[str, Any]:
    if not widget.columns:
        msg = f"table `{name}` lists no columns"
        raise _fail(msg)
    spec = {
        "version": LVDASH_VERSION["table"],
        "widgetType": "table",
        "encodings": {"columns": [{"fieldName": c, "displayName": c} for c in widget.columns]},
        "frame": _frame(widget.title),
    }
    return _widget(name, widget.dataset, [_field(c) for c in widget.columns], spec, detail=True)


def _chart(name: str, widget: Chart) -> dict[str, Any]:
    if widget.kind not in CHART_KINDS:
        msg = f"chart `{name}` has unknown kind `{widget.kind}`; use one of {', '.join(CHART_KINDS)}"
        raise _fail(msg)
    if not widget.ys:
        msg = f"chart `{name}` draws no series"
        raise _fail(msg)
    if widget.aggregate:
        fields = [_field(widget.x), *(_aggregate(widget.aggregate, y) for y in widget.ys)]
        names = [f["name"] for f in fields[1:]]
    else:
        fields = [_field(widget.x), *(_field(y) for y in widget.ys)]
        names = list(widget.ys)
    spec = {
        "version": LVDASH_VERSION[widget.kind],
        "widgetType": widget.kind,
        "encodings": {
            "x": {"fieldName": widget.x, "scale": {"type": "categorical"}, "displayName": widget.x},
            "y": {
                "scale": {"type": "quantitative"},
                "fields": [{"fieldName": n, "displayName": n} for n in names],
            },
        },
        "frame": _frame(widget.title),
    }
    return _widget(name, widget.dataset, fields, spec, detail=not widget.aggregate)


def widget_columns(widget: Widget) -> tuple[str, ...]:
    """Return the dataset columns ``widget`` reads (an aggregate is unwrapped to its column)."""
    match widget:
        case Filter() | Counter():
            return (widget.column,)
        case Table():
            return widget.columns
        case Chart():
            return (widget.x, *widget.ys)
        case Text():
            return ()


def _widget_dataset(widget: Widget) -> str:
    return "" if isinstance(widget, Text) else widget.dataset


def widget_fields(dashboard: Dashboard) -> list[tuple[str, str, str]]:
    """Return ``(page, dataset, column)`` for every column a widget of ``dashboard`` reads."""
    return [
        (page.name, _widget_dataset(item.widget), column)
        for page in dashboard.pages
        for item in page.items
        for column in widget_columns(item.widget)
    ]


def _title_of(widget: Widget) -> str:
    match widget:
        case Counter() | Table() | Chart():
            return widget.title
        case Filter():
            return widget.column
        case Text():
            return widget.lines[0] if widget.lines else "text"


def widget_ids(dashboard: Dashboard) -> dict[tuple[int, int], str]:
    """Return the id of each widget, keyed by ``(page index, item index)``.

    An explicit ``name`` is kept; otherwise the id is a slug of the page id and the title, with a numeric suffix on
    collision. Ids depend on declaration order only, so they stay the same from one render to the next.
    """
    ids: dict[tuple[int, int], str] = {}
    taken: set[str] = set()
    for p, page in enumerate(dashboard.pages):
        for i, item in enumerate(page.items):
            if item.widget.name:
                if item.widget.name in taken:
                    msg = f"widget id `{item.widget.name}` is used twice"
                    raise _fail(msg)
                taken.add(item.widget.name)
                ids[p, i] = item.widget.name
    for p, page in enumerate(dashboard.pages):
        for i, item in enumerate(page.items):
            if (p, i) in ids:
                continue
            base = f"{page.name}_{_slug(_title_of(item.widget)) or 'widget'}"
            candidate, n = base, 1
            while candidate in taken:
                n += 1
                candidate = f"{base}_{n}"
            taken.add(candidate)
            ids[p, i] = candidate
    return ids


def _check_layout(page: Page, ids: dict[tuple[int, int], str], index: int) -> None:
    taken: set[tuple[int, int]] = set()
    for i, item in enumerate(page.items):
        where = f"page `{page.name}`, widget `{ids[index, i]}`"
        if item.x < 0 or item.y < 0 or item.width <= 0 or item.height <= 0:
            msg = f"{where} has a negative position or an empty size"
            raise _fail(msg)
        if item.x + item.width > GRID_WIDTH:
            msg = f"{where} leaves the {GRID_WIDTH}-cell grid"
            raise _fail(msg)
        cells = {(x, y) for x in range(item.x, item.x + item.width) for y in range(item.y, item.y + item.height)}
        if cells & taken:
            msg = f"{where} overlaps another widget"
            raise _fail(msg)
        taken |= cells


def check(dashboard: Dashboard) -> dict[tuple[int, int], str]:
    """Check ``dashboard`` and return its widget ids; raise :class:`ValidationError` on the first problem."""
    if not dashboard.pages:
        msg = "declares no pages"
        raise _fail(msg)
    columns: dict[str, tuple[str, ...]] = {}
    for dataset in dashboard.datasets:
        if dataset.name in columns:
            msg = f"dataset `{dataset.name}` is declared twice"
            raise _fail(msg)
        columns[dataset.name] = dataset_columns(dataset)
    page_names = [page.name for page in dashboard.pages]
    if len(page_names) != len(set(page_names)):
        msg = "page ids repeat"
        raise _fail(msg)
    ids = widget_ids(dashboard)
    for p, page in enumerate(dashboard.pages):
        _check_layout(page, ids, p)
        for i, item in enumerate(page.items):
            _check_widget(item, ids[p, i], columns)
    return ids


def _check_widget(item: Place, name: str, columns: dict[str, tuple[str, ...]]) -> None:
    dataset = _widget_dataset(item.widget)
    if isinstance(item.widget, Text):
        return
    if dataset not in columns:
        msg = f"widget `{name}` reads the unknown dataset `{dataset}`"
        raise _fail(msg)
    for column in widget_columns(item.widget):
        if column not in columns[dataset]:
            msg = f"widget `{name}` reads column `{column}`, which dataset `{dataset}` does not select"
            raise _fail(msg)


def _dataset(dataset: Dataset, names: Mapping[str, str] | Callable[[str], str]) -> dict[str, Any]:
    lines = resolve_sql(dataset.sql, names).strip("\n").splitlines()
    return {
        "name": dataset.name,
        "displayName": dataset.display_name or dataset.name.replace("_", " "),
        "queryLines": [f"{line}\n" for line in lines],
    }


def _render_widget(widget: Widget, name: str) -> dict[str, Any]:
    match widget:
        case Filter():
            return _filter(name, widget)
        case Counter():
            return _counter(name, widget)
        case Table():
            return _table(name, widget)
        case Chart():
            return _chart(name, widget)
        case Text():
            return {"name": name, "multilineTextboxSpec": {"lines": list(widget.lines)}}


def render(dashboard: Dashboard, names: Mapping[str, str] | Callable[[str], str] | None = None) -> dict[str, Any]:
    """Return the dashboard (the content of a ``.lvdash.json``) with its placeholders resolved through ``names``.

    ``names`` maps each logical name to the physical table or view name of the deploy target, or is a callable doing
    so; a dataset that uses no placeholder needs none.
    """
    ids = check(dashboard)
    resolved = names if names is not None else {}
    pages = [
        {
            "name": page.name,
            "displayName": page.title,
            "pageType": "PAGE_TYPE_CANVAS",
            "layout": [
                {
                    "widget": _render_widget(item.widget, ids[p, i]),
                    "position": {"x": item.x, "y": item.y, "width": item.width, "height": item.height},
                }
                for i, item in enumerate(page.items)
            ],
        }
        for p, page in enumerate(dashboard.pages)
    ]
    return {"datasets": [_dataset(d, resolved) for d in dashboard.datasets], "pages": pages}


def to_json(definition: dict[str, Any]) -> str:
    """Return the canonical text of a rendered definition (sorted keys)."""
    return json.dumps(definition, sort_keys=True)


__all__ = [
    "LVDASH_VERSION",
    "check",
    "dataset_columns",
    "placeholders",
    "reads",
    "render",
    "resolve_sql",
    "select_columns",
    "to_json",
    "widget_columns",
    "widget_fields",
    "widget_ids",
]

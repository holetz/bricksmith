"""Render a :class:`CatalogReport` as browsable Markdown pages: an index, one page per schema and one per table."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from bricksmith.catalogdocs.render import _cell, _grid, _row

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from bricksmith.catalogdocs.model import CatalogReport, TableDoc

#: Above this many downstream consumers, a table page groups them by the consumer's scope.
GROUP_LIMIT = 10
INDEX = "index.md"
TABLES = "tables"
SCHEMAS = "schemas"
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")


def _file(name: str) -> str:
    return _UNSAFE.sub("_", name) + ".md"


def table_page(name: str) -> str:
    """Return the page path of a logical table, relative to the pages directory."""
    return f"{TABLES}/{_file(name)}"


def schema_page(scope: str) -> str:
    """Return the page path of a logical scope, relative to the pages directory."""
    return f"{SCHEMAS}/{_file(scope)}"


def _line(*cells: str) -> str:
    """Return a table row of cells that are already escaped (links included)."""
    return "| " + " | ".join(cells) + " |"


def _link(text: str, target: str) -> str:
    return f"[{_cell(text)}]({target.replace(' ', '%20')})"


def _scope(task: str) -> str:
    return task.partition("[")[0].rpartition(".")[0]


def _explorer(workspace_url: str | None, physical: str) -> str | None:
    parts = physical.split(".")
    if not workspace_url or len(parts) != 3 or not all(parts):  # noqa: PLR2004 - catalog.schema.table
        return None
    return f"{workspace_url.rstrip('/')}/explore/data/{'/'.join(parts)}"


def _downstream(table: TableDoc, known: Mapping[str, str]) -> list[str]:
    def item(task: str) -> str:
        return f"- {_link(task, '../' + known[task]) if task in known else _cell(task)}"

    if not table.downstream:
        return ["- none", ""]
    if len(table.downstream) <= GROUP_LIMIT:
        return [*(item(t) for t in table.downstream), ""]
    groups: dict[str, list[str]] = {}
    for task in table.downstream:
        groups.setdefault(_scope(task), []).append(task)
    lines: list[str] = []
    for scope in sorted(groups):
        lines += [f"- {_cell(scope)} ({len(groups[scope])})", *(f"  {item(t)}" for t in groups[scope])]
    return [*lines, ""]


def _table(table: TableDoc, outputs: Mapping[str, str], source_root: str, workspace_url: str | None) -> str:
    """Return one table page; ``outputs`` maps a producing task id to the page of a table it writes."""
    root = source_root.strip("/")
    source = f"../{root}/" if root else "../"
    lines = [f"# {_cell(table.name)}", ""]
    if table.description:
        lines += [_cell(table.description), ""]
    lines += [
        f"- Schema: {_link(table.scope, '../' + schema_page(table.scope))}",
        f"- Physical: {_cell(table.physical)}",
        f"- Status: {_cell(table.status)}",
    ]
    if table.grain:
        lines.append(f"- Grain: {_cell(', '.join(table.grain))}")
    explorer = _explorer(workspace_url, table.physical)
    if explorer:
        lines.append(f"- Catalog Explorer: <{explorer}>")
    if table.detail:
        partitions = ", ".join(table.detail.partition_columns) or "none"
        lines += [
            f"- Size (bytes): {table.detail.size_bytes}",
            f"- Files: {table.detail.num_files}",
            f"- Partitioned by: {_cell(partitions)}",
        ]
    lines += ["", "## Produced by", ""]
    lines += [f"- {_link(f'{s.task} ({s.path}:{s.line})', f'{source}{s.path}#L{s.line}')}" for s in table.sources]
    lines += ["- none", ""] if not table.sources else [""]
    if table.columns:
        lines += ["## Columns", ""]
        lines += _grid(
            ("Column", "Type", "Sensitivity", "Description", "Code"),
            [
                _line(
                    _cell(c.name),
                    _cell(c.type),
                    _cell(c.sensitivity),
                    _cell(c.description),
                    _link(f"{c.code.path}:{c.code.line}", f"{source}{c.code.path}#L{c.code.line}") if c.code else "-",
                )
                for c in table.columns
            ],
        )
    lines += ["## Upstream", ""]
    lines += [f"- {_link(name, '../' + table_page(name))}" for name in table.upstream] or ["- none"]
    lines += ["", "## External reads", ""]
    lines += [f"- {_cell(x.resource)} (read by {_cell(x.task)})" for x in table.external] or ["- none"]
    lines += ["", f"## Downstream ({len(table.downstream)})", ""]
    lines += _downstream(table, outputs)
    return "\n".join(lines).rstrip("\n") + "\n"


def _schema(scope: str, tables: list[TableDoc]) -> str:
    lines = [f"# {_cell(scope)}", "", _link("Catalog index", "../" + INDEX), ""]
    lines += _grid(
        ("Table", "Status", "Downstream", "Description"),
        [
            _line(
                _link(t.name, "../" + table_page(t.name)), _cell(t.status), str(len(t.downstream)), _cell(t.description)
            )
            for t in tables
        ],
    )
    return "\n".join(lines).rstrip("\n") + "\n"


def _index(report: CatalogReport, scopes: dict[str, list[TableDoc]]) -> str:
    lines = ["# Catalog", ""]
    if report.revision:
        lines += [f"Revision: {_cell(report.revision)}", ""]
    if not report.registry_loaded:
        lines += ["Registry: not provided; column metadata is incomplete.", ""]
    lines += ["## Schemas", ""]
    lines += _grid(
        ("Schema", "Tables"),
        [_line(_link(scope, schema_page(scope)), str(len(scopes[scope]))) for scope in sorted(scopes)],
    )
    lines += ["## Downstream index", ""]
    lines += _grid(
        ("Table", "Schema", "Downstream", "Upstream"),
        [
            _line(_link(t.name, table_page(t.name)), _cell(t.scope), str(len(t.downstream)), str(len(t.upstream)))
            for t in report.tables
        ],
    )
    readers: dict[str, set[str]] = {}
    for table in report.tables:
        for read in table.external:
            readers.setdefault(read.resource, set()).add(read.task)
    lines += ["## External resources", ""]
    lines += _grid(("Resource", "Read by"), [_row(name, ", ".join(sorted(readers[name]))) for name in sorted(readers)])
    return "\n".join(lines).rstrip("\n") + "\n"


def to_pages(report: CatalogReport, *, source_root: str = "", workspace_url: str | None = None) -> dict[str, str]:
    """Return every page as ``{relative posix path: Markdown}``, identical for identical reports.

    ``source_root`` is the project root relative to the pages directory (posix), used for source links;
    ``workspace_url`` enables Catalog Explorer links. Nothing here does I/O.
    """
    scopes: dict[str, list[TableDoc]] = {}
    for table in report.tables:
        scopes.setdefault(table.scope, []).append(table)
    outputs: dict[str, str] = {}
    for table in report.tables:
        for producer in table.producers:
            outputs.setdefault(producer, table_page(table.name))
    pages = {INDEX: _index(report, scopes)}
    pages.update({schema_page(scope): _schema(scope, tables) for scope, tables in scopes.items()})
    pages.update({table_page(t.name): _table(t, outputs, source_root, workspace_url) for t in report.tables})
    return dict(sorted(pages.items()))


def write_pages(directory: Path, pages: Mapping[str, str]) -> None:
    """Write ``pages`` under ``directory`` and delete generated ``*.md`` pages the set no longer contains.

    Only ``*.md`` files directly under ``tables/`` and ``schemas/`` are ever deleted; nothing else is touched.
    """
    for sub in (TABLES, SCHEMAS):
        folder = directory / sub
        if folder.is_dir():
            for stale in folder.glob("*.md"):
                if f"{sub}/{stale.name}" not in pages and stale.is_file():
                    stale.unlink()
    for relative, text in pages.items():
        path = directory / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

"""The ``catalog`` command group: ``catalog render``; offline, never imports task modules."""

from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.cli.common import global_parent
from bricksmith.errors import EXIT_OK, ConfigError, UsageError

if TYPE_CHECKING:
    import argparse

    from bricksmith.catalogdocs.model import CatalogReport, TableDetail
    from bricksmith.graph.model import TaskGraph
    from bricksmith.storage.provenance import WriteProvenance

# Exemption expiry is a gate concern; pinning the date keeps catalog bytes independent of the clock.
_CATALOG_DATE = date.min


def _live(args: argparse.Namespace, graph: TaskGraph) -> tuple[dict[str, WriteProvenance], dict[str, TableDetail]]:
    """Read every output's last-write provenance and storage detail: metadata-only queries, never a data scan."""
    from bricksmith.catalogdocs.live import read_details  # noqa: PLC0415
    from bricksmith.cli.common import context_from_args  # noqa: PLC0415
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration, loaded where used
    from bricksmith.storage.provenance import read_all  # noqa: PLC0415

    physicals = sorted({o.physical for o in graph.outputs})
    spark = Clients(context_from_args(args)).spark()
    return dict(read_all(spark, physicals)), read_details(spark, physicals)


def _write_pages(args: argparse.Namespace, report: CatalogReport) -> None:
    from bricksmith.catalogdocs.pages import to_pages, write_pages  # noqa: PLC0415

    directory = Path(args.pages)
    source_root = Path(os.path.relpath(Path(args.project).resolve(), directory.resolve())).as_posix()
    pages = to_pages(report, source_root="" if source_root == "." else source_root, workspace_url=args.workspace_url)
    try:
        write_pages(directory, pages)
    except OSError as error:
        msg = f"cannot write pages to {args.pages}: {error}"
        raise UsageError(msg) from None


def _render(args: argparse.Namespace) -> int:
    from bricksmith.catalogdocs.model import build_catalog  # noqa: PLC0415 - keeps parser light
    from bricksmith.catalogdocs.render import to_json, to_markdown  # noqa: PLC0415 - keeps parser light
    from bricksmith.graph.build import load_graph  # noqa: PLC0415
    from bricksmith.registry.model import load_registry  # noqa: PLC0415

    if args.pages and (args.output or args.format == "json" or args.json):
        msg = "--pages writes Markdown pages; it cannot be combined with --output, --format json or --json"
        raise UsageError(msg)
    registry = load_registry(args.registry) if args.registry else None
    if args.description:
        from bricksmith.description.graph import graph_from_description  # noqa: PLC0415
        from bricksmith.description.model import load_description  # noqa: PLC0415

        graph = graph_from_description(load_description(Path(args.description)))
    else:
        config = Path(args.project) / "bricksmith.toml"
        if not config.is_file():
            msg = f"{config} not found: --project must be a project root holding bricksmith.toml"
            raise ConfigError(msg)
        graph = load_graph(args.project, today=_CATALOG_DATE)
    provenance, details = _live(args, graph) if args.live else (None, None)
    root = None if args.description else Path(args.project)
    report = build_catalog(graph, registry, provenance, details, project_root=root, revision=args.revision or "")
    if args.pages:
        _write_pages(args, report)
        return EXIT_OK
    text = to_json(report) if args.format == "json" or args.json else to_markdown(report)
    if args.output:
        try:
            Path(args.output).write_text(text, encoding="utf-8", newline="\n")
        except OSError as error:
            msg = f"cannot write {args.output}: {error}"
            raise UsageError(msg) from None
    else:
        sys.stdout.write(text)
    return EXIT_OK


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``catalog render``."""
    group = subparsers.add_parser("catalog", help="offline data and model catalog", parents=[global_parent()])
    commands = group.add_subparsers(dest="command", required=True)
    render = commands.add_parser("render", help="render the catalog as Markdown or JSON", parents=[global_parent()])
    render.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    render.add_argument(
        "--description",
        help="read tasks, outputs and edges from this project description JSON instead of discovering task modules",
    )
    render.add_argument("--registry", help="column registry TOML; absent means incomplete metadata")
    render.add_argument("--format", choices=("markdown", "json"), default="markdown")
    render.add_argument(
        "--live",
        action="store_true",
        help=(
            "also read each table's last write (task, run, plan, revision) from its Delta history and its size, "
            "file count and partition columns from DESCRIBE DETAIL (metadata only, never a data scan); "
            "needs a workspace"
        ),
    )
    render.add_argument("--output", help="write to this file instead of stdout")
    render.add_argument(
        "--pages",
        metavar="DIR",
        help="write browsable Markdown pages (index, one per schema, one per table) under DIR instead of one report",
    )
    render.add_argument(
        "--revision",
        help="stamp this revision (for example a commit id) on the index page and in the JSON",
    )
    render.add_argument("--workspace-url", help="workspace URL for Catalog Explorer links on the pages")
    render.set_defaults(handler=_render)

"""The ``platform`` command group: ``sync``, ``render``, ``list``, ``show`` and ``search``.

Only ``sync`` reads the network, and only without ``--from-file``. Every other command reads the store files offline.
A feed that is refused (a ``DOCTYPE``, an entity, a size over the cap, a non-HTTPS URL, a failed read) fails the whole
sync with exit 4 and writes nothing.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from bricksmith.cli.common import emit, global_parent
from bricksmith.errors import EXIT_OK, UsageError, ValidationError
from bricksmith.platformkb import feeds
from bricksmith.platformkb.config import KINDS, PlatformConfig, Source, load_config
from bricksmith.platformkb.model import STAGES, Record
from bricksmith.platformkb.render import render
from bricksmith.platformkb.store import Store, month_of, search

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

#: Fetches one source's feed; tests replace it so no sync touches the network.
fetcher: Callable[[Source], bytes] = feeds.fetch
DEFAULT_LIMIT = 50


def _config(args: argparse.Namespace) -> PlatformConfig:
    return load_config(args.project, args.config)


def _today(args: argparse.Namespace) -> str:
    return args.today or datetime.now(UTC).date().isoformat()


def _sources(args: argparse.Namespace, config: PlatformConfig) -> list[tuple[Source, bytes]]:
    declared = {source.name: source for source in config.sources}
    if args.from_file:
        name = args.source or "file"
        kind = args.kind or (declared[name].kind if name in declared else "rss")
        return [(Source(name, "https://file.invalid/", kind), feeds.read_file(args.from_file))]
    if args.kind:
        msg = "--kind applies only with --from-file"
        raise UsageError(msg)
    if args.source and args.source not in declared:
        msg = f"source {args.source!r} is not declared (declared: {', '.join(declared)})"
        raise ValidationError(msg)
    chosen = [declared[args.source]] if args.source else list(config.sources)
    return [(source, fetcher(source)) for source in chosen]


def _sync(args: argparse.Namespace) -> int:
    config = _config(args)
    today = _today(args)
    parsed = [
        (source, feeds.parse_feed(source.name, source.kind, data, today)) for source, data in _sources(args, config)
    ]
    store = Store(config.dir)
    report: list[dict[str, Any]] = []
    lines: list[str] = []
    for source, result in parsed:
        added = store.append(result.records)
        report.append({"known": added.known, "new": added.new, "refused": list(result.refused), "source": source.name})
        lines.append(f"{source.name}: {added.new} new, {added.known} known, {len(result.refused)} refused")
        lines += [f"  refused {reason}" for reason in result.refused]
    emit(args, {"dir": str(config.dir), "sources": report}, "\n".join(lines))
    return EXIT_OK


def _render(args: argparse.Namespace) -> int:
    config = _config(args)
    written = render(Store(config.dir).load(), config.dir, frontmatter=args.frontmatter)
    names = [path.relative_to(config.dir).as_posix() for path in written]
    emit(args, {"dir": str(config.dir), "written": names}, "\n".join(f"wrote {config.dir / name}" for name in names))
    return EXIT_OK


def _line(record: Record) -> str:
    return f"{record.id} {record.published} {record.stage:<15} {record.source}: {record.title}"


def _listing(args: argparse.Namespace, records: list[Record]) -> int:
    shown = records[: args.limit]
    emit(
        args,
        {"count": len(records), "records": [record.to_dict() for record in shown]},
        "\n".join([*map(_line, shown), f"{len(shown)} of {len(records)} records"]),
    )
    return EXIT_OK


def _list(args: argparse.Namespace) -> int:
    records = Store(_config(args).dir).load()
    for chosen, keep in (
        (args.stage, lambda r: r.stage == args.stage),
        (args.source, lambda r: r.source == args.source),
        (args.month, lambda r: month_of(r) == args.month),
    ):
        if chosen:
            records = [record for record in records if keep(record)]
    return _listing(args, sorted(records, key=lambda record: record.sort_key, reverse=True))


def _show(args: argparse.Namespace) -> int:
    record = Store(_config(args).dir).find(args.id)
    text = "\n".join(
        [
            record.title,
            f"id:         {record.id}",
            f"source:     {record.source}",
            f"published:  {record.published}",
            f"stage:      {record.stage}",
            f"runtime:    {record.runtime or '-'}",
            f"categories: {', '.join(record.categories) or '-'}",
            f"first seen: {record.first_seen}",
            f"link:       {record.url}",
            "",
            record.excerpt,
        ]
    )
    emit(args, {"record": record.to_dict()}, text)
    return EXIT_OK


def _search(args: argparse.Namespace) -> int:
    return _listing(args, search(Store(_config(args).dir).load(), " ".join(args.query)))


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``platform sync|render|list|show|search``."""
    group = subparsers.add_parser(
        "platform",
        help="the platform knowledge store: sync release feeds, render, list, show, search",
        parents=[global_parent()],
    )
    commands = group.add_subparsers(dest="command", required=True)

    def command(name: str, help_text: str) -> argparse.ArgumentParser:
        parser = commands.add_parser(name, help=help_text, parents=[global_parent()])
        parser.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
        parser.add_argument("--config", help="a TOML file holding the [platform] table, instead of bricksmith.toml")
        return parser

    sync = command("sync", "read the declared feeds and append the new entries to the store")
    sync.add_argument("--source", help="read only this declared source (names the records with --from-file)")
    sync.add_argument("--from-file", help="read a saved feed instead of the network")
    sync.add_argument("--kind", choices=KINDS, help="the format of --from-file (default: the source's, else rss)")
    sync.add_argument("--today", help="date stamped as first seen (default: today, UTC)")
    sync.set_defaults(handler=_sync)

    rendered = command("render", "write the monthly digests and the index from the store")
    rendered.add_argument("--frontmatter", action="store_true", help="add the knowledge-bundle front matter to digests")
    rendered.set_defaults(handler=_render)

    listed = command("list", "list stored records, newest first")
    listed.add_argument("--stage", choices=STAGES, help="only this release stage")
    listed.add_argument("--source", help="only this source")
    listed.add_argument("--month", help="only this month, yyyy-mm")
    listed.add_argument(
        "--limit", type=int, default=DEFAULT_LIMIT, help=f"most records shown (default: {DEFAULT_LIMIT})"
    )
    listed.set_defaults(handler=_list)

    shown = command("show", "show one record by id or unique id prefix")
    shown.add_argument("id", help="a record id or a unique prefix of one")
    shown.set_defaults(handler=_show)

    found = command("search", "search the stored records for every word given, offline")
    found.add_argument("query", nargs="+", help="words to find in the title, categories, runtime, stage or excerpt")
    found.add_argument(
        "--limit", type=int, default=DEFAULT_LIMIT, help=f"most records shown (default: {DEFAULT_LIMIT})"
    )
    found.set_defaults(handler=_search)

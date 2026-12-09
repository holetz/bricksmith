"""The ``milestone`` command group: declare, undo and read the milestones of a periodic run's period.

``milestone declare`` and ``milestone undo`` preview the ledger entry they would append and write it only with
``--apply``; nothing is ever changed or removed (:mod:`bricksmith.runner.milestones`). ``milestone status`` lists the
period's entries and the milestones that stand; with ``--require`` it exits 4 naming every missing one, so a script can
gate a stage on it. The ledger table is read through a SQL warehouse (``--warehouse``) or, without it, the Spark
session of the selected context. The author defaults to the selected context's workspace identity.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.cli.common import context_from_args, emit, global_parent
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

    from bricksmith.runner.milestones import MilestoneLedger


def _workspace_ledger(args: argparse.Namespace) -> MilestoneLedger:
    """Return the Delta ledger of ``--table`` over ``--warehouse``, else over the context's Spark session."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integrations load where used
    from bricksmith.runner.milestones_delta import DeltaMilestoneLedger  # noqa: PLC0415
    from bricksmith.runner.queue_delta import SparkStatements  # noqa: PLC0415

    clients = Clients(context_from_args(args))
    if args.warehouse:
        from bricksmith.monitor.stability.sql import SqlRunner  # noqa: PLC0415

        return DeltaMilestoneLedger(SqlRunner(clients.workspace(), args.warehouse), args.table)
    return DeltaMilestoneLedger(SparkStatements(clients.spark()), args.table)


def _workspace_identity(args: argparse.Namespace) -> str:
    """Return the user name of the selected context's workspace identity."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integrations load where used

    return str(Clients(context_from_args(args)).workspace().current_user.me().user_name or "")


#: Returns the ledger a command reads and appends to; tests replace it.
ledger_factory: Callable[[argparse.Namespace], MilestoneLedger] = _workspace_ledger
#: Returns the default author; tests replace it.
identity_factory: Callable[[argparse.Namespace], str] = _workspace_identity


def _author(args: argparse.Namespace) -> str:
    return args.author or identity_factory(args)


def _declare(args: argparse.Namespace) -> int:
    from bricksmith.runner.milestones import declare  # noqa: PLC0415 - keeps parser construction light

    write = declare(
        ledger_factory(args), args.period, args.milestone, author=_author(args), evidence=args.evidence,
        apply=args.apply,
    )  # fmt: skip
    emit(args, write.to_dict(), "\n".join(write.lines()))
    return EXIT_OK


def _undo(args: argparse.Namespace) -> int:
    from bricksmith.runner.milestones import undo  # noqa: PLC0415 - keeps parser construction light

    write = undo(
        ledger_factory(args), args.period, args.milestone, author=_author(args), reason=args.reason, apply=args.apply
    )
    emit(args, write.to_dict(), "\n".join(write.lines()))
    return EXIT_OK


def _status(args: argparse.Namespace) -> int:
    from bricksmith.runner.milestones import ordered, read_standing  # noqa: PLC0415

    ledger = ledger_factory(args)
    resolution = read_standing(ledger, args.period)  # the fold the gate runs, over the same read
    entries = ordered(resolution.entries)
    found = resolution.found
    missing = [m for m in dict.fromkeys(args.require) if m not in found]
    payload: dict[str, object] = {
        "period": args.period,
        "entries": [e.to_dict() for e in entries],
        "standing": {name: entry.to_dict() for name, entry in sorted(found.items())},
        "required": list(args.require),
        "missing": missing,
        "closed": dict(sorted(resolution.closed.items())),
    }
    lines = [e.line() for e in entries] or [f"no milestone entries for period {args.period}"]
    lines.append("standing: " + (", ".join(sorted(found)) or "none"))
    lines.extend(reason for _, reason in sorted(resolution.closed.items()))
    if args.require:
        lines.append("missing: " + (", ".join(missing) or "none"))
    emit(args, payload, "\n".join(lines))
    return EXIT_VALIDATION if missing else EXIT_OK


def _ledger_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--table", required=True, help="the ledger table: catalog.schema.table or delta.`/path`")
    parser.add_argument("--period", required=True, help="the period the milestones belong to, e.g. 2026-11")
    parser.add_argument(
        "--warehouse", metavar="ID", help="read the table through this SQL warehouse (default: the Spark session)"
    )


def _entry_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--milestone", required=True, help="the milestone name (project content)")
    parser.add_argument("--author", help="who declares it (default: the selected context's workspace identity)")
    parser.add_argument("--apply", action="store_true", help="append the entry instead of only printing it")


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``milestone declare``, ``milestone undo`` and ``milestone status``."""
    group = subparsers.add_parser(
        "milestone", help="declare, undo and read the milestones of a periodic run", parents=[global_parent()]
    )
    commands = group.add_subparsers(dest="command", required=True)

    declare = commands.add_parser(
        "declare", help="declare a milestone for a period; previews unless --apply", parents=[global_parent()]
    )
    _ledger_options(declare)
    _entry_options(declare)
    declare.add_argument("--evidence", required=True, help="what shows the stage may begin")
    declare.set_defaults(handler=_declare)

    undo = commands.add_parser(
        "undo",
        help="cancel a standing milestone by appending an undo entry; previews unless --apply",
        parents=[global_parent()],
    )
    _ledger_options(undo)
    _entry_options(undo)
    undo.add_argument("--reason", required=True, help="why the declaration no longer holds")
    undo.set_defaults(handler=_undo)

    status = commands.add_parser(
        "status",
        help="list a period's entries and standing milestones; exits 4 when a --require is missing",
        parents=[global_parent()],
    )
    _ledger_options(status)
    status.add_argument(
        "--require", action="append", default=[], metavar="MILESTONE", help="a milestone that must stand (repeatable)"
    )
    status.set_defaults(handler=_status)

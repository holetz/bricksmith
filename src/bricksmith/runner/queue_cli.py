"""The ``queue`` command group: the status of a durable queue, its reaper, and reopening failed and blocked tasks.

``queue status`` reads the run's rows and reports counts, live claims, suspects and the reap it would apply; it writes
nothing unless ``--reap`` is given. ``queue reopen --failed --blocked`` previews the tasks it would return to pending
and writes only with ``--apply``. The queue table is read through a SQL warehouse (``--warehouse``) or, without it,
the Spark session of the selected context.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.cli.common import context_from_args, emit, emit_error, global_parent
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION, UsageError

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

    from bricksmith.runner.queue import QueueStore


def _workspace_store(args: argparse.Namespace) -> QueueStore:
    """Return the Delta queue store of ``--table`` over ``--warehouse``, else over the context's Spark session."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integrations load where used
    from bricksmith.runner.queue_delta import DeltaQueueStore, SparkStatements  # noqa: PLC0415

    clients = Clients(context_from_args(args))
    if args.warehouse:
        from bricksmith.monitor.stability.sql import SqlRunner  # noqa: PLC0415

        return DeltaQueueStore(SqlRunner(clients.workspace(), args.warehouse), args.table)
    return DeltaQueueStore(SparkStatements(clients.spark()), args.table)


#: Returns the queue store a command reads; tests replace it.
store_factory: Callable[[argparse.Namespace], QueueStore] = _workspace_store


def _runlog(args: argparse.Namespace) -> Path:
    from bricksmith.ops.runlog import DEFAULT_PATH  # noqa: PLC0415 - keeps parser construction light

    return Path(args.project) / DEFAULT_PATH


def _status(args: argparse.Namespace) -> int:
    from bricksmith.runner.queue import AttemptBudget  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.runner.queue_reap import queue_status  # noqa: PLC0415

    budget = AttemptBudget(queue=args.budget) if args.budget is not None else None
    store = store_factory(args)
    if not store.rows(args.run_id):
        msg = f"run {args.run_id} is not queued in {args.table}"
        raise UsageError(msg)
    status = queue_status(store, args.run_id, runlog=_runlog(args), budget=budget, reap=args.reap)
    emit(args, status.to_dict(), "\n".join(status.lines()))
    return EXIT_OK


def _reopen(args: argparse.Namespace) -> int:
    from bricksmith.runner.queue_marks import QueueMarkError, reopen_states  # noqa: PLC0415

    if not (args.failed or args.blocked):
        msg = "queue reopen needs --failed, --blocked or both"
        raise UsageError(msg)
    try:
        mark = reopen_states(
            store_factory(args), args.run_id, failed=args.failed, blocked=args.blocked, apply=args.apply
        )
    except QueueMarkError as error:
        emit_error(error, as_json=args.json)
        return EXIT_VALIDATION
    lines = mark.lines() if mark.changes else ["nothing to reopen", *mark.lines()[-1:]]
    emit(args, mark.to_dict(), "\n".join(lines))
    return EXIT_OK


def _queue_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--table", required=True, help="the queue table: catalog.schema.table or delta.`/path`")
    parser.add_argument("--run-id", required=True, help="the queued run")
    parser.add_argument(
        "--warehouse", metavar="ID", help="read the table through this SQL warehouse (default: the Spark session)"
    )


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``queue status`` and ``queue reopen``."""
    group = subparsers.add_parser(
        "queue", help="inspect, reap and reopen a durable task queue", parents=[global_parent()]
    )
    commands = group.add_subparsers(dest="command", required=True)

    status = commands.add_parser(
        "status",
        help="counts per state, live claims, suspects and the reap that would apply; writes nothing without --reap",
        parents=[global_parent()],
    )
    _queue_options(status)
    status.add_argument(
        "--project", default=".", help="project root whose run log the reaper closes records in (default: .)"
    )
    status.add_argument("--budget", type=int, metavar="CLAIMS", help="show the run's claims against this budget")
    status.add_argument(
        "--reap",
        action="store_true",
        help="release dead workers' claims to suspect and close their run records as abandoned",
    )
    status.set_defaults(handler=_status)

    reopen = commands.add_parser(
        "reopen",
        help="return every failed and/or blocked task to pending; previews unless --apply",
        parents=[global_parent()],
    )
    _queue_options(reopen)
    reopen.add_argument("--failed", action="store_true", help="reopen the failed tasks")
    reopen.add_argument("--blocked", action="store_true", help="reopen the blocked tasks")
    reopen.add_argument("--apply", action="store_true", help="write the change instead of only printing it")
    reopen.set_defaults(handler=_reopen)

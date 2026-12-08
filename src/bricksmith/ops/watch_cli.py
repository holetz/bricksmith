"""``ops watch`` and ``ops watch-history``: one readiness evaluation per call, and the transitions recorded so far.

``ops watch`` evaluates the ``[[ops.inputs]]`` of the project for a period (and each ``--slice``), appends a transition
to the state table only when the state changed, notifies once per transition and prints the command that opens the run.
It exits 0 whatever the state, so a scheduled task does not fail because inputs are not ready. It starts a run only
when ``[ops.watcher] mode = "start"`` is configured; there is no command-line switch for it. The state table is read
through a SQL warehouse (``--warehouse``) or, without it, the Spark session of the selected context.
"""

from __future__ import annotations

import shlex
import subprocess
from typing import TYPE_CHECKING

from bricksmith.cli.common import context_from_args, emit, global_parent
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

    from bricksmith.ops.notify import AlertNotifier
    from bricksmith.ops.readiness import TableInspector
    from bricksmith.ops.watcher import ReadinessStateStore, RunStarter, WatchScope


def _workspace_store(args: argparse.Namespace) -> ReadinessStateStore:
    """Return the Delta state table of ``--table`` over ``--warehouse``, else over the context's Spark session."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integrations load where used
    from bricksmith.ops.watcher_delta import DeltaStateStore  # noqa: PLC0415
    from bricksmith.runner.queue_delta import SparkStatements  # noqa: PLC0415

    clients = Clients(context_from_args(args))
    if args.warehouse:
        from bricksmith.monitor.stability.sql import SqlRunner  # noqa: PLC0415

        return DeltaStateStore(SqlRunner(clients.workspace(), args.warehouse), args.table)
    return DeltaStateStore(SparkStatements(clients.spark()), args.table)


def _default_inspector(args: argparse.Namespace) -> TableInspector:
    from bricksmith.ops.cli import default_inspector  # noqa: PLC0415 - the one place that builds the inspector

    return default_inspector(args)


def _log_notifier(_: argparse.Namespace) -> AlertNotifier:
    from bricksmith.ops.adapters import LogAdapter  # noqa: PLC0415
    from bricksmith.ops.notify import AlertNotifier  # noqa: PLC0415

    return AlertNotifier([LogAdapter()])


class CommandStarter:
    """Starts a run by executing the declared command as an argument list, without a shell."""

    def start(self, command: str, scope: WatchScope) -> None:  # noqa: ARG002 - the command already names the scope
        """Run ``command``; a non-zero exit raises."""
        subprocess.run(shlex.split(command), check=True)  # noqa: S603


#: Each returns what a command uses; tests replace them.
store_factory: Callable[[argparse.Namespace], ReadinessStateStore] = _workspace_store
inspector_factory: Callable[[argparse.Namespace], TableInspector] = _default_inspector
notifier_factory: Callable[[argparse.Namespace], AlertNotifier] = _log_notifier
starter_factory: Callable[[argparse.Namespace], RunStarter] = lambda _: CommandStarter()  # noqa: E731


def _watch(args: argparse.Namespace) -> int:
    from bricksmith.ops.budgets import load_ops_config  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.ops.watcher import START, WatchScope, load_watcher_config, watch_once  # noqa: PLC0415

    inputs = load_ops_config(args.project).inputs
    config = load_watcher_config(args.project)
    store, inspector, notifier = store_factory(args), inspector_factory(args), notifier_factory(args)
    starter = starter_factory(args) if config.mode == START else None
    results = [
        watch_once(
            WatchScope(args.period, name), inputs, inspector, store, config=config, notifier=notifier, starter=starter
        )
        for name in args.slice or [""]
    ]
    emit(args, {"results": [r.to_dict() for r in results]}, "\n".join(line for r in results for line in r.lines()))
    return EXIT_VALIDATION if any(r.start_error for r in results) else EXIT_OK


def _history(args: argparse.Namespace) -> int:
    store = store_factory(args)
    rows = store.history(args.period, args.slice[0] if args.slice else None)
    lines = [t.line() for t in rows] or [f"no transitions recorded for period {args.period}"]
    emit(args, {"period": args.period, "transitions": [t.to_dict() for t in rows]}, "\n".join(lines))
    return EXIT_OK


def _state_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--table", required=True, help="the state table: catalog.schema.table or delta.`/path`")
    parser.add_argument("--period", required=True, help="the period watched, e.g. 2026-11")
    parser.add_argument("--slice", action="append", default=[], help="a slice of the period (repeatable)")
    parser.add_argument(
        "--warehouse", metavar="ID", help="read the table through this SQL warehouse (default: the Spark session)"
    )


def register(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``watch`` and ``watch-history`` under the ``ops`` group."""
    watch = commands.add_parser(
        "watch",
        help="evaluate input readiness once, record a transition, notify once and print the command that opens the run",
        parents=[global_parent()],
    )
    _state_options(watch)
    watch.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    watch.set_defaults(handler=_watch)

    history = commands.add_parser(
        "watch-history", help="list the readiness transitions recorded for a period", parents=[global_parent()]
    )
    _state_options(history)
    history.set_defaults(handler=_history)

"""The common deployed entrypoint: ``python -m bricksmith.runner.entrypoint`` from a job task.

It resolves the same explicit context as the local CLI (``--env``, ``--profile``, ``--target``
and the process environment) and applies either a reviewed plan or a selection; ``--period``
(a date or ``first..last``, empty to derive from today) sets the reference date of period tasks,
and ``--today`` the date a selection without ``--period`` derives it from (a deployed job passes
its start date, so every task of one run resolves the same periods). ``--sheet`` runs a load sheet saved by
``run plan --sheet --out`` under its ceiling, as ``run apply --sheet`` does; ``run submit`` launches it this way.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from bricksmith.cli.common import BricksmithParser, add_global_options, emit_error
from bricksmith.errors import EXIT_UNEXPECTED, EXIT_VALIDATION, BricksmithError
from bricksmith.runner.service import add_run_options, add_selection_options, apply_plans, selected_plans, sheet_plans

if TYPE_CHECKING:
    from collections.abc import Sequence

    from bricksmith.runner.io import ExternalProvider, TableIO


def run_entrypoint(
    argv: Sequence[str] | None = None,
    *,
    table_io: TableIO | None = None,
    externals: ExternalProvider | None = None,
) -> int:
    """Apply a plan or selection from ``argv``; return the CLI exit code.

    ``table_io`` and ``externals`` inject the table backend and the external I/O provider.
    """
    args_list = list(sys.argv[1:] if argv is None else argv)
    parser = BricksmithParser(prog="python -m bricksmith.runner.entrypoint")
    add_global_options(parser, top=True)
    add_selection_options(parser)
    add_run_options(parser)
    parser.add_argument("--plan", help="reviewed plan file; without it the selection options build one")
    parser.add_argument("--sheet", metavar="FILE", help="a saved load sheet: runs its plans under its ceiling")
    try:
        args = parser.parse_args(args_list)
        if args.sheet:
            sheet, graph = sheet_plans(args)
            if sheet.verdict != "run":
                sys.stderr.write(f"the load sheet says {sheet.verdict}: {sheet.reason}; plan the load again\n")
                return EXIT_VALIDATION
            return apply_plans(args, sheet.plans, graph, table_io, externals, ceiling=sheet.ceiling_seconds)
        plans, graph = selected_plans(args, table_io)
        return apply_plans(args, plans, graph, table_io, externals)
    except BricksmithError as error:
        emit_error(error, as_json="--json" in args_list)
        return error.exit_code
    except Exception as error:  # noqa: BLE001 - last-resort mapping to the unexpected exit code
        emit_error(BricksmithError(f"{type(error).__name__}: {error}"), as_json="--json" in args_list)
        return EXIT_UNEXPECTED


def main() -> None:
    """End the process with the run's exit code; this is the ``bricksmith-run`` console script.

    A Databricks ``python_wheel_task`` calls the entry-point function and ignores what it returns, so a
    failed or blocked task would leave the job task (and the run) successful; raising ``SystemExit``
    makes a non-zero code fail it. A zero code returns normally: the job runtime reports even
    ``SystemExit(0)`` as a failed task.
    """
    code = run_entrypoint()
    if code != 0:
        raise SystemExit(code)


if __name__ == "__main__":
    main()

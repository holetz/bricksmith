"""The ``costs`` command group: ``report`` and ``check`` over the rows of the project cost table.

The rows come from a ``.csv`` or ``.jsonl`` file (``--rows``, no workspace) or from the cost table through one SQL
warehouse (``--table`` and ``--warehouse``, the explicit profile). ``check`` evaluates the six rules of
:mod:`bricksmith.costs.checks` and exits 4 when one fails; ``report`` prints spend by attribution, SKU or day.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from bricksmith.cli.common import context_from_args, emit, global_parent
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION, UsageError, ValidationError

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from bricksmith.costs.config import CostsConfig

_WINDOW = re.compile(r"^(\d+)d?$")
#: The days the movers rule compares: this week and the one before.
_MOVER_DAYS = 14


def _build_runner(args: argparse.Namespace) -> Any:  # noqa: ANN401 - a SqlRunner or a fake
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration, loaded where used
    from bricksmith.monitor.stability.sql import SqlRunner  # noqa: PLC0415

    return SqlRunner(Clients(context_from_args(args)).workspace(), args.warehouse, timeout_seconds=300)


#: Builds the SQL runner ``--table`` reads through; tests replace it.
runner_factory: Callable[[argparse.Namespace], Any] = _build_runner


def history_days(config: CostsConfig) -> int:
    """Return how many days of rows every rule needs: the window, the anomaly baseline and the movers' two weeks."""
    lag = config.billing_lag_days
    return max(config.window_days, config.baseline_days + config.recent_days + lag, _MOVER_DAYS + lag)


def read_table(runner: Any, table: str, since: date) -> list[dict[str, Any]]:  # noqa: ANN401 - a SqlRunner or a fake
    """Return the rows of ``table`` from ``since`` through ``runner``; the date is a parameter, the name is checked."""
    statement = f"SELECT * FROM {table} WHERE usage_date >= CAST(:since AS DATE)"  # noqa: S608 - the name is validated
    return list(runner.run(statement, {"since": since.isoformat()}))


def _as_of(args: argparse.Namespace) -> date:
    if not args.as_of:
        return datetime.now(UTC).date()
    try:
        return date.fromisoformat(args.as_of)
    except ValueError:
        msg = f"--as-of must be an ISO date, got {args.as_of!r}"
        raise UsageError(msg) from None


def _window(text: str | None, default: int) -> int:
    if not text:
        return default
    found = _WINDOW.match(text)
    if not found or not int(found.group(1)):
        msg = f"--window must be a number of days such as 30d, got {text!r}"
        raise UsageError(msg)
    return int(found.group(1))


def _table_name(value: str, flag: str) -> str:
    from bricksmith.costs.config import _TABLE  # noqa: PLC0415 - the one name rule

    if not _TABLE.match(value):
        msg = f"{flag} must be a table name such as catalog.schema.table, got {value!r}"
        raise UsageError(msg)
    return value


def _rows(
    args: argparse.Namespace, config: CostsConfig, as_of: date, days: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]] | None, str]:
    """Return the usage rows, the wasted rows (``None`` when none were given) and the cost table's name."""
    if args.rows and args.table:
        msg = "pass --rows (a file) or --table (the cost table), not both"
        raise UsageError(msg)
    if args.rows:
        from bricksmith.monitor.cli import load_rows  # noqa: PLC0415 - loaded where used

        return load_rows(args.rows), load_rows(args.wasted_rows) if args.wasted_rows else None, ""
    table = _table_name(args.table or config.table, "--table") if (args.table or config.table) else ""
    if not table:
        msg = "pass --rows <file> or --table <name> (or declare [costs] table in bricksmith.toml)"
        raise UsageError(msg)
    if not args.warehouse:
        msg = "--table reads through a SQL warehouse: pass --warehouse"
        raise UsageError(msg)
    runner, since = runner_factory(args), as_of - timedelta(days=days)
    wasted_name = args.wasted_table or config.wasted_table
    usage = read_table(runner, table, since)
    wasted = read_table(runner, _table_name(wasted_name, "--wasted-table"), since) if wasted_name else None
    return usage, wasted, table


def _config_for(project: Path | str) -> CostsConfig:
    from bricksmith.costs.config import load_costs_config  # noqa: PLC0415 - loaded where used

    return load_costs_config(project)


def _check(args: argparse.Namespace) -> int:
    from bricksmith.costs.checks import run_checks  # noqa: PLC0415 - loaded where used

    config, as_of = _config_for(args.project), _as_of(args)
    rows, wasted, _ = _rows(args, config, as_of, history_days(config))
    found = run_checks(rows, config, as_of, wasted)
    emit(args, found.to_dict(), found.to_text())
    return EXIT_VALIDATION if found.failed else EXIT_OK


def _report(args: argparse.Namespace) -> int:
    from bricksmith.costs import report  # noqa: PLC0415 - loaded where used

    config, as_of = _config_for(args.project), _as_of(args)
    window = _window(args.window, config.window_days)
    rows, _, table = _rows(args, config, as_of, window)
    try:
        found = report.build(rows, as_of=as_of, window_days=window, by=args.by)
    except ValidationError as error:
        raise UsageError(error.message) from None
    payload: Mapping[str, Any] = found
    if args.html:
        payload = {**found, "html": str(report.write_html(args.html, found, table=table or config.table))}
    emit(args, dict(payload), report.to_text(found) + (f"\nhtml: {payload['html']}" if args.html else ""))
    return EXIT_OK


def _source(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    parser.add_argument("--rows", help="usage_daily rows as a local .csv or .jsonl file (no workspace needed)")
    parser.add_argument("--table", help="the cost table to read through --warehouse (default: [costs] table)")
    parser.add_argument("--warehouse", help="SQL warehouse id that reads --table")
    parser.add_argument("--as-of", help="ISO date the window ends on (default: today, UTC)")


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``costs report|check``."""
    group = subparsers.add_parser(
        "costs", help="FinOps over the project cost table: report and check", parents=[global_parent()]
    )
    commands = group.add_subparsers(dest="command", required=True)

    report = commands.add_parser(
        "report", help="spend by attribution, SKU or day for a window", parents=[global_parent()]
    )
    _source(report)
    report.add_argument("--window", help="days the report covers, such as 30d (default: [costs] window_days)")
    report.add_argument("--by", default="attribution", help="attribution, sku or day (default: attribution)")
    report.add_argument("--html", help="also write the self-contained HTML report to this path")
    report.set_defaults(handler=_report, wasted_rows=None, wasted_table=None)

    check = commands.add_parser(
        "check", help="evaluate the FinOps rules FO001..FO006; exits 4 when one fails", parents=[global_parent()]
    )
    _source(check)
    check.add_argument("--wasted-rows", help="wasted-runs rows as a local .csv or .jsonl file (FO003)")
    check.add_argument("--wasted-table", help="the wasted-runs table to read (default: [costs] wasted_table)")
    check.set_defaults(handler=_check)

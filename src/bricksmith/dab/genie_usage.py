"""Genie usage rows: messages, feedback, benchmark results and warehouse cost, collected for the usage tables.

:class:`~bricksmith.tasks.genie_usage.GenieUsageTable` calls :func:`build_frame` with its ``genie_usage`` option and a
:class:`UsageSources`. Messages and ratings come from the Genie API (the portal's :class:`GenieApi` protocol), triage
rows from the portal's local triage log, benchmark results from the runs ``bundle genie-test`` stores, and cost from
``system.billing.usage`` for the declared warehouses. Message text is written only into a declared restricted scope
(:func:`text_allowed`). Nothing here imports the SDK at module load; tests pass fake sources.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.billing.pricing import priced_usage
from bricksmith.errors import ValidationError
from bricksmith.tasks.genie_usage import SCHEMAS, TEXT_COLUMNS

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

    from bricksmith.dab.genie_quality import GenieQualityPort
    from bricksmith.dashboards.model import Dashboard
    from bricksmith.portal.genie.api import GenieApi
    from bricksmith.portal.genie.models import Message
    from bricksmith.runner.context import TaskContext

LOG = logging.getLogger(__name__)

_PRICED = priced_usage()
#: The cost statement: usage of the declared warehouses joined with the list price in force, per day and SKU.
_COST_SQL = (
    "SELECT u.usage_date AS usage_date, u.usage_metadata.warehouse_id AS warehouse_id, u.sku_name AS sku_name, "
    f"u.usage_unit AS usage_unit, SUM(u.usage_quantity) AS quantity, {_PRICED.money} AS list_cost "
    f"{_PRICED.from_clause} "
    "WHERE u.usage_metadata.warehouse_id IN ({ids}) AND u.usage_date >= date_sub(current_date(), {days}) "
    "GROUP BY u.usage_date, u.usage_metadata.warehouse_id, u.sku_name, u.usage_unit"
)
#: The kinds read from system tables through the run's SQL.
_SQL_KINDS = ("cost", "agent_cost", "model_cost")
#: The time format ``bundle genie-test`` prefixes each stored run's file name with.
RUN_STAMP = "%Y%m%dT%H%M%SZ"


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class UsageSources:
    """Where the rows come from: a Genie API, a SQL runner returning row mappings, and the clock.

    ``quality`` is the benchmark eval-run port a ``usage_run_benchmarks`` task evaluates through, and ``target`` the
    bundle target its stored runs are stamped with.
    """

    genie: Callable[[], GenieApi] | None = None
    sql: Callable[[str], Sequence[Mapping[str, Any]]] | None = None
    now: Callable[[], datetime] = field(default=_now)
    quality: Callable[[], GenieQualityPort] | None = None
    target: str = ""


def default_sources(ctx: TaskContext, options: Mapping[str, Any]) -> UsageSources:
    """Return the sources of a task run: the SDK Genie client of the run's context and the run's Spark SQL."""

    def genie() -> GenieApi:
        from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration loaded where used
        from bricksmith.portal.genie.api import SdkGenie  # noqa: PLC0415 - loaded where used

        return SdkGenie(Clients(ctx.execution).workspace())

    def sql(text: str) -> list[dict[str, Any]]:
        spark = getattr(ctx.io, "spark", None)
        if spark is None:
            msg = "the Genie cost table needs a Spark session to read the system tables"
            raise ValidationError(msg)
        return [row.asDict() for row in spark.sql(text).collect()]

    def quality() -> GenieQualityPort:
        from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration loaded where used
        from bricksmith.dab.genie_quality import SdkGenieQuality  # noqa: PLC0415 - loaded where used

        return SdkGenieQuality(Clients(ctx.execution).workspace())

    needs_genie = options["kind"] in ("messages", "feedback")
    runs = bool(options.get("run_benchmarks"))
    return UsageSources(
        genie=genie if needs_genie else None,
        sql=sql if options["kind"] in _SQL_KINDS else None,
        quality=quality if runs else None,
        target=(ctx.execution.bundle_target or "") if runs else "",
    )


# -- the text policy -------------------------------------------------------------------------------------------------


def text_allowed(options: Mapping[str, Any], physical: str) -> bool:
    """Return whether message text may be written to ``physical`` (``catalog.schema.table``).

    Text is written only when ``include_text`` is set and the target's ``catalog.schema`` is a declared text scope;
    text requested for any other target raises :class:`ValidationError` before anything is read.
    """
    if not options.get("include_text"):
        return False
    parts = physical.replace("`", "").split(".")
    scope = ".".join(parts[:-1])
    if scope not in options.get("text_scopes", ()):
        msg = (
            f"{physical}: message text is written only into a declared restricted scope "
            f"({', '.join(options.get('text_scopes', ())) or 'none declared'}); set usage_include_text = False "
            "or add the target's catalog.schema to usage_text_scopes"
        )
        raise ValidationError(msg)
    return True


# -- parsing helpers -------------------------------------------------------------------------------------------------


def parse_time(value: object) -> datetime | None:
    """Return ``value`` (epoch milliseconds, or ISO text) as an aware UTC datetime, or ``None``."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    text = str(value).strip()
    if text.isdigit():
        return datetime.fromtimestamp(int(text) / 1000, UTC)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _gate(row: dict[str, Any], kind: str, *, text: bool) -> dict[str, Any]:
    """Null the text columns of ``row`` unless ``text`` is allowed."""
    if not text:
        for column in TEXT_COLUMNS[kind]:
            row[column] = None
    return row


def _space_messages(api: GenieApi, options: Mapping[str, Any]) -> Iterator[tuple[str, str, str, Message]]:
    """Yield ``(space id, space title, conversation id, message)`` for the recent conversations of each space."""
    titles = {space.id: space.title for space in api.spaces()}
    spaces = list(options.get("spaces") or titles)
    for space in spaces:
        for conversation in api.conversations(space, int(options.get("conversations", 50))):
            for message in api.messages(space, conversation.id):
                yield space, titles.get(space, ""), conversation.id, message


# -- the collectors --------------------------------------------------------------------------------------------------


def message_rows(api: GenieApi, options: Mapping[str, Any], *, text: bool, loaded_at: datetime) -> list[dict]:
    """Return one ``messages`` row per message of the recent conversations of the declared spaces."""
    rows: list[dict[str, Any]] = []
    for space, title, conversation, message in _space_messages(api, options):
        created = parse_time(message.created)
        row = {
            "space_id": space,
            "space_title": title,
            "conversation_id": conversation,
            "message_id": message.id,
            "created_at": created,
            "created_date": created.date() if created else None,
            "status": message.status,
            "failed": message.failed,
            "rating": message.rating,
            "has_sql": bool(message.sql),
            "question": message.question,
            "answer": message.answer,
            "sql": message.sql,
            "loaded_at": loaded_at,
        }
        rows.append(_gate(row, "messages", text=text))
    return rows


def _feedback_row(**values: Any) -> dict[str, Any]:  # noqa: ANN401 - one row's values
    return {column: values.get(column) for column in SCHEMAS["feedback"]}


def feedback_rows(
    api: GenieApi | None, triage: Sequence[Mapping[str, Any]], options: Mapping[str, Any], *, text: bool,
    loaded_at: datetime,
) -> list[dict]:  # fmt: skip
    """Return a ``feedback`` row per rated message (``source = rating``) and per triage log row (``triage``)."""
    rows: list[dict[str, Any]] = []
    if api is not None:
        for space, _title, conversation, message in _space_messages(api, options):
            if message.rating == "none":
                continue
            row = _feedback_row(
                space_id=space, conversation_id=conversation, message_id=message.id, source="rating",
                rating=message.rating, recorded_at=parse_time(message.created) or loaded_at,
                question=message.question, loaded_at=loaded_at,
            )  # fmt: skip
            rows.append(_gate(row, "feedback", text=text))
    spaces = set(options.get("spaces") or ())
    for entry in triage:
        space = str(entry.get("space", ""))
        if spaces and space not in spaces:
            continue
        row = _feedback_row(
            space_id=space, conversation_id=str(entry.get("conversation", "")),
            message_id=str(entry.get("message", "")), source="triage", triage_class=entry.get("class"),
            decision=entry.get("decision"), spec=entry.get("spec"),
            reviewer=entry.get("by"), recorded_at=parse_time(entry.get("at")) or loaded_at, note=entry.get("note"),
            question=entry.get("question"), corrected_sql=entry.get("sql") or None,
            instruction=entry.get("instruction") or None, loaded_at=loaded_at,
        )  # fmt: skip
        rows.append(_gate(row, "feedback", text=text))
    return rows


def read_triage(path: str) -> list[dict[str, Any]]:
    """Return the rows of the triage log at ``path`` (none when it is unset or missing).

    A line that cannot be read is left out of the rows and counted in a warning; the file is not changed.
    """
    if not path:
        return []
    from bricksmith.portal.genie.triage import TriageStore  # noqa: PLC0415 - the portal's log format, loaded where used

    rows, unread = TriageStore(Path(path)).read()
    if unread:
        LOG.warning(
            "%d line(s) of the triage log (usage_triage) could not be read: the feedback table is built without them",
            unread,
        )
    return rows


def _run_at(path: Path) -> datetime | None:
    try:
        return datetime.strptime(path.name.split("-", 1)[0], RUN_STAMP).replace(tzinfo=UTC)
    except ValueError:
        return None


def _stored_runs(history: Path) -> list[tuple[datetime | None, Path, dict[str, Any]]]:
    """Return ``(run time, path, run)`` for each stored run under ``history``, oldest first; other files are skipped."""
    runs: list[tuple[datetime | None, Path, dict[str, Any]]] = []
    for path in sorted(history.rglob("*.json")) if history.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict) and "run_id" in data:
            runs.append((_run_at(path), path, data))
    return sorted(runs, key=lambda item: (item[0] or datetime.min.replace(tzinfo=UTC), str(item[1])))


def _detail(result: object, name: str) -> Any:  # noqa: ANN401 - one stored JSON value
    return result.get(name) if isinstance(result, dict) else None


def benchmark_rows(history: Path, options: Mapping[str, Any], *, loaded_at: datetime) -> list[dict]:
    """Return one ``benchmarks`` row per question of each run stored under ``history`` (searched recursively).

    A run that never finished carries no verdicts and adds no row; a file that is not a stored run is skipped. A row is
    a ``regression`` when its question passed in the previous finished run of the same space and fails in this one.
    Runs stored before the details existed leave the detail columns null.
    """
    spaces = set(options.get("spaces") or ())
    previous: dict[str, dict[str, str]] = {}
    rows: list[dict[str, Any]] = []
    for run_at, _path, data in _stored_runs(history):
        space_id = str(data.get("space_id", ""))
        verdicts = {str(k): str(v) for k, v in dict(data.get("verdicts") or {}).items()}
        before = previous.get(space_id or str(data.get("space", "")), {})
        if verdicts:
            previous[space_id or str(data.get("space", ""))] = verdicts
        if spaces and space_id not in spaces:
            continue
        results = dict(data.get("results") or {})
        for question, verdict in sorted(verdicts.items()):
            detail = results.get(question)
            reasons = _detail(detail, "reasons")
            rows.append({
                "space": str(data.get("space", "")), "space_id": space_id, "run_id": str(data["run_id"]),
                "run_at": run_at, "status": str(data.get("status", "")), "question": question, "verdict": verdict,
                "assessment": _detail(detail, "assessment"),
                "reasons": ",".join(str(item) for item in reasons) if isinstance(reasons, list) else None,
                "sql": _detail(detail, "sql") or None, "manual": _detail(detail, "manual"),
                "mode": data.get("mode"), "revision": data.get("revision") or None,
                "target": data.get("target") or None,
                "regression": before.get(question) == "pass" and verdict == "fail", "loaded_at": loaded_at,
            })  # fmt: skip
    return rows


def run_benchmarks(options: Mapping[str, Any], sources: UsageSources) -> None:
    """Run one benchmark evaluation per declared space id, each stored under ``<history>/<space id>``."""
    if sources.quality is None:
        msg = "usage_run_benchmarks needs a benchmark eval-run source"
        raise ValidationError(msg)
    from bricksmith.dab.genie_quality import run_benchmark  # noqa: PLC0415 - loaded where used

    port = sources.quality()
    history = Path(str(options["history"]))
    for space in options["spaces"]:
        run_benchmark(port, (space, space), history / space, target=sources.target, now=sources.now)


def cost_sql(warehouses: Sequence[str], days: int) -> str:
    """Return the statement summing the declared warehouses' usage and list cost per day and SKU over ``days``.

    The warehouse ids are validated plain identifiers (``usage_warehouses``), so quoting them is safe.
    """
    ids = ", ".join(f"'{warehouse}'" for warehouse in warehouses)
    return _COST_SQL.format(ids=ids, days=int(days))


def cost_rows(raw: Sequence[Mapping[str, Any]], *, loaded_at: datetime) -> list[dict]:
    """Return the ``cost`` rows of the cost statement's result."""
    rows: list[dict[str, Any]] = []
    for item in raw:
        day = item.get("usage_date")
        rows.append({
            "usage_date": date.fromisoformat(day) if isinstance(day, str) else day,
            "warehouse_id": item.get("warehouse_id"), "sku_name": item.get("sku_name"),
            "usage_unit": item.get("usage_unit"),
            "quantity": None if item.get("quantity") is None else float(item["quantity"]),
            "list_cost": None if item.get("list_cost") is None else float(item["list_cost"]),
            "loaded_at": loaded_at,
        })  # fmt: skip
    return rows


def collect(options: Mapping[str, Any], sources: UsageSources, physical: str) -> list[dict[str, Any]]:
    """Return the rows of the option's kind for the target ``physical``; the text policy is checked first."""
    kind = str(options["kind"])
    text = text_allowed(options, physical) if TEXT_COLUMNS[kind] else False
    loaded_at = sources.now()
    if kind in ("messages", "feedback") and sources.genie is None:
        msg = f"the Genie usage {kind} table needs a Genie API source"
        raise ValidationError(msg)
    if kind == "messages":
        return message_rows(sources.genie(), options, text=text, loaded_at=loaded_at)  # type: ignore[misc]
    if kind == "feedback":
        triage = read_triage(str(options.get("triage") or ""))
        return feedback_rows(sources.genie(), triage, options, text=text, loaded_at=loaded_at)  # type: ignore[misc]
    if kind == "benchmarks":
        if options.get("run_benchmarks"):
            run_benchmarks(options, sources)
        return benchmark_rows(Path(str(options["history"])), options, loaded_at=loaded_at)
    if sources.sql is None:
        msg = f"the Genie usage {kind} table needs a SQL source"
        raise ValidationError(msg)
    if kind in ("agent_cost", "model_cost"):
        from bricksmith.dab import genie_cost  # noqa: PLC0415 - loaded where used

        read = genie_cost.agent_cost if kind == "agent_cost" else genie_cost.model_cost
        return read(options, sources.sql, loaded_at)
    raw = sources.sql(cost_sql(options["warehouses"], int(options["cost_days"])))
    return cost_rows(raw, loaded_at=loaded_at)


def ddl(kind: str) -> str:
    """Return the Spark DDL schema of ``kind``."""
    return ", ".join(f"`{name}` {kind_name.upper()}" for name, kind_name in SCHEMAS[kind].items())


def build_frame(ctx: TaskContext, options: Mapping[str, Any], sources: object) -> object:
    """Collect the rows for the task's single target and return them as a DataFrame of the kind's schema."""
    if not isinstance(sources, UsageSources):
        msg = f"usage_sources must return UsageSources, got {type(sources).__name__}"
        raise ValidationError(msg)
    kind = str(options["kind"])
    rows = collect(options, sources, ctx.entry.targets[0].physical)
    spark = getattr(ctx.io, "spark", None)
    if spark is None:
        msg = "the Genie usage tables are written through a Spark session"
        raise ValidationError(msg)
    columns = list(SCHEMAS[kind])
    return spark.createDataFrame([tuple(row.get(c) for c in columns) for row in rows], ddl(kind))


# -- the tracking dashboard ------------------------------------------------------------------------------------------

_LOGICAL = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")
#: Each dataset's title and query; ``str.format`` turns ``{{{{{messages}}}}}`` into the ``{{logical}}`` placeholder.
_DASHBOARD_SQL = {
    "daily": (
        "Messages per day",
        (
            "SELECT created_date AS day, space_title AS space, COUNT(*) AS messages, "
            "SUM(CASE WHEN failed THEN 1 ELSE 0 END) AS failures, "
            "SUM(CASE WHEN rating = 'negative' THEN 1 ELSE 0 END) AS negative "
            "FROM {{{{{messages}}}}} GROUP BY created_date, space_title"
        ),
    ),
    "ratings": ("Ratings", "SELECT rating, COUNT(*) AS messages FROM {{{{{messages}}}}} GROUP BY rating"),
    "triage": (
        "Triage",
        (
            "SELECT triage_class, decision, COUNT(*) AS entries "
            "FROM {{{{{feedback}}}}} WHERE source = 'triage' GROUP BY triage_class, decision"
        ),
    ),
    "benchmarks": (
        "Benchmark runs",
        (
            "SELECT run_at, space, SUM(CASE WHEN verdict = 'pass' THEN 1 ELSE 0 END) AS passed, "
            "SUM(CASE WHEN verdict = 'fail' THEN 1 ELSE 0 END) AS failed, "
            "SUM(CASE WHEN verdict = 'review' THEN 1 ELSE 0 END) AS review, COUNT(*) AS questions "
            "FROM {{{{{benchmarks}}}}} GROUP BY run_at, space"
        ),
    ),
    "cost": (
        "Warehouse cost",
        (
            "SELECT usage_date, warehouse_id, SUM(quantity) AS quantity, SUM(list_cost) AS list_cost "
            "FROM {{{{{cost}}}}} GROUP BY usage_date, warehouse_id"
        ),
    ),
}


def usage_dashboard(
    *, messages: str = "genie_messages", feedback: str = "genie_feedback", benchmarks: str = "genie_benchmarks",
    cost: str = "genie_cost", title: str = "Genie usage",
) -> Dashboard:  # fmt: skip
    """Return the tracking dashboard over the four usage tables, named by their logical (task output) names.

    Deploy it with :func:`bricksmith.dashboards.bundle.dashboard_resources`, whose ``names`` map each logical name to
    the target's physical table. No dataset selects a text column, so the dashboard shows counts only.
    """
    from bricksmith.dashboards.model import Chart, Counter, Dashboard, Dataset, Filter, Page, Place, Table  # noqa: PLC0415 - loaded where used

    tables = {"messages": messages, "feedback": feedback, "benchmarks": benchmarks, "cost": cost}
    bad = sorted(name for name in tables.values() if not _LOGICAL.match(name))
    if bad:
        msg = f"logical table names must be plain identifiers, got {bad}"
        raise ValidationError(msg)
    datasets = tuple(
        Dataset(name, sql.format(**tables), display_name=shown) for name, (shown, sql) in _DASHBOARD_SQL.items()
    )
    usage = Page(
        "usage",
        "Usage",
        (
            Place(Filter("daily", "space"), 0, 0, 2, 1),
            Place(Counter("daily", "messages", "Messages"), 0, 1, 2, 2),
            Place(Counter("daily", "failures", "Failures"), 2, 1, 2, 2),
            Place(Counter("daily", "negative", "Negative ratings"), 4, 1, 2, 2),
            Place(Chart("daily", "day", ("messages", "failures"), "Messages per day", kind="line", aggregate="SUM"),
                  0, 3, 6, 4),
            Place(Chart("ratings", "rating", ("messages",), "Ratings", aggregate="SUM"), 0, 7, 6, 4),
        ),
    )  # fmt: skip
    quality = Page(
        "quality",
        "Quality",
        (
            Place(Table("triage", ("triage_class", "decision", "entries"), "Triage"), 0, 0, 6, 4),
            Place(
                Chart("benchmarks", "run_at", ("passed", "failed", "review"), "Benchmark runs", aggregate="SUM"),
                0,
                4,
                6,
                4,
            ),
        ),
    )
    spend = Page(
        "cost",
        "Cost",
        (
            Place(Counter("cost", "list_cost", "List cost"), 0, 0, 3, 2),
            Place(Counter("cost", "quantity", "Usage quantity"), 3, 0, 3, 2),
            Place(Chart("cost", "usage_date", ("list_cost",), "Cost per day", aggregate="SUM"), 0, 2, 6, 4),
        ),
    )
    return Dashboard(datasets, (usage, quality, spend), display_name=title)


__all__ = [
    "RUN_STAMP",
    "UsageSources",
    "benchmark_rows",
    "build_frame",
    "collect",
    "cost_rows",
    "cost_sql",
    "ddl",
    "default_sources",
    "feedback_rows",
    "message_rows",
    "parse_time",
    "read_triage",
    "run_benchmarks",
    "text_allowed",
    "usage_dashboard",
]

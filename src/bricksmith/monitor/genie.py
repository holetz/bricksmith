"""Genie agent answer quality and drift: measurements over the usage and benchmark rows, default rules and alerts.

The rows are the ``messages`` and ``benchmarks`` kinds of :class:`bricksmith.tasks.GenieUsageTable` (columns by name),
read from the tables in a job or from row files on a laptop. Everything here is pure Python: no Spark, no SDK.
Rules are ordinary :class:`~bricksmith.monitor.reference.AlertRule` values evaluated by
:func:`~bricksmith.monitor.alerts.evaluate`; each breach becomes one :class:`bricksmith.ops.AlertEvent` for
:class:`bricksmith.ops.AlertNotifier` to deliver.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from bricksmith.monitor.alerts import ALERT, ERROR_CLASS, Evaluation, evaluate
from bricksmith.monitor.measure import UNAVAILABLE, Measurement
from bricksmith.monitor.reference import AlertRule
from bricksmith.ops.notify import AlertEvent

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

KIND = "genie_quality"
PASS_RATE = "genie_pass_rate"  # noqa: S105 - a metric name
PASS_RATE_DROP = "genie_pass_rate_drop"  # noqa: S105 - a metric name
NEW_BAD = "genie_new_bad"
SQL_SHAPE_CHANGED = "genie_sql_shape_changed"
FAILURE_RATE = "genie_failure_rate"
NEGATIVE_RATE = "genie_negative_rate"
UNANSWERED_RATE = "genie_unanswered_rate"
METRICS = (PASS_RATE, PASS_RATE_DROP, NEW_BAD, SQL_SHAPE_CHANGED, FAILURE_RATE, NEGATIVE_RATE, UNANSWERED_RATE)

_STRING = re.compile(r"'(?:[^']|'')*'")
_NUMBER = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.])")
_SPACE = re.compile(r"\s+")


def sql_shape(sql: str) -> str:
    """Return the shape of ``sql``: string and numeric literals replaced by ``?``, whitespace collapsed, lower case.

    Two statements that differ only in a filter value share a shape; a changed table, join, column or aggregate does
    not.
    """
    text = _NUMBER.sub("?", _STRING.sub("?", sql))
    return _SPACE.sub(" ", text).strip().rstrip(";").strip().lower()


def _time(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if value is None or str(value).strip() == "":
        return None
    try:
        parsed = datetime.fromisoformat(str(value).strip())
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _flag(value: object) -> bool:
    return value is True or str(value).strip().lower() in ("true", "1")


def _text(value: object) -> str:
    return "" if value is None else str(value)


@dataclass(frozen=True)
class _Run:
    """One stored benchmark run of one agent: its questions' verdicts, SQL and regression flags."""

    run_id: str
    run_at: datetime | None
    revision: str
    target: str
    verdicts: dict[str, str] = field(default_factory=dict)
    sql: dict[str, str] = field(default_factory=dict)
    regressions: int = 0

    @property
    def graded(self) -> int:
        return sum(1 for verdict in self.verdicts.values() if verdict in ("pass", "fail"))

    @property
    def pass_rate(self) -> float | None:
        graded = self.graded
        passed = sum(1 for verdict in self.verdicts.values() if verdict == "pass")
        return passed / graded if graded else None


def _runs(benchmarks: Iterable[Mapping[str, Any]]) -> dict[str, list[_Run]]:
    """Return each agent's runs, oldest first; the agent is the row's ``space`` (or ``space_id`` when empty)."""
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for row in benchmarks:
        run_id = _text(row.get("run_id"))
        agent = _text(row.get("space")) or _text(row.get("space_id"))
        if not run_id or not agent:
            continue
        run = grouped.setdefault(
            (agent, run_id),
            {"run_at": _time(row.get("run_at")), "revision": "", "target": "", "verdicts": {}, "sql": {}, "bad": 0},
        )
        run["revision"] = run["revision"] or _text(row.get("revision"))
        run["target"] = run["target"] or _text(row.get("target"))
        question = _text(row.get("question"))
        run["verdicts"][question] = _text(row.get("verdict"))
        if row.get("sql"):
            run["sql"][question] = _text(row.get("sql"))
        run["bad"] += 1 if _flag(row.get("regression")) else 0
    runs: dict[str, list[_Run]] = {}
    for (agent, run_id), data in grouped.items():
        runs.setdefault(agent, []).append(
            _Run(run_id, data["run_at"], data["revision"], data["target"], data["verdicts"], data["sql"], data["bad"])
        )
    oldest = datetime.min.replace(tzinfo=UTC)
    return {agent: sorted(items, key=lambda run: (run.run_at or oldest, run.run_id)) for agent, items in runs.items()}


def _measurement(  # noqa: PLR0913 - one value per Measurement field
    metric: str, agent: str, value: float | None, *, count: int, detail: Mapping[str, Any], reason: str
) -> Measurement:
    if value is None:
        return Measurement(metric, agent, "", None, status=UNAVAILABLE, reason=reason, count=count, detail=detail)
    return Measurement(metric, agent, "", float(value), count=count, detail=detail)


def benchmark_measurements(benchmarks: Iterable[Mapping[str, Any]]) -> list[Measurement]:
    """Return pass rate, pass-rate drop, new BAD and SQL shape change for each agent's latest benchmark run.

    ``review`` questions are neither passes nor failures and stay out of the pass rate. The drop is the previous run's
    pass rate minus the latest's, so a positive value is worse. A metric that needs a previous run is ``unavailable``
    when there is only one.
    """
    measurements: list[Measurement] = []
    for agent, runs in sorted(_runs(benchmarks).items()):
        latest = runs[-1]
        previous = runs[-2] if len(runs) > 1 else None
        detail = {
            "revision": latest.revision, "target": latest.target, "run_id": latest.run_id,
            "previous_run_id": previous.run_id if previous else "",
        }  # fmt: skip
        rate = latest.pass_rate
        measurements.append(
            _measurement(PASS_RATE, agent, rate, count=latest.graded, detail=detail, reason="no graded question")
        )
        before = previous.pass_rate if previous else None
        drop = before - rate if rate is not None and before is not None else None
        reason = "no previous graded run" if previous is None or before is None else "no graded question"
        measurements.append(
            _measurement(PASS_RATE_DROP, agent, drop, count=latest.graded, detail=detail, reason=reason)
        )
        bad = latest.regressions
        measurements.append(_measurement(NEW_BAD, agent, bad, count=len(latest.verdicts), detail=detail, reason=""))
        earlier = previous.sql if previous else {}
        compared = sorted(set(latest.sql) & set(earlier))
        changed = sum(1 for q in compared if sql_shape(latest.sql[q]) != sql_shape(earlier[q]))
        shape = changed if compared else None
        reason = "no previous run" if previous is None else "no question with SQL in both runs"
        measurements.append(
            _measurement(SQL_SHAPE_CHANGED, agent, shape, count=len(compared), detail=detail, reason=reason)
        )
    return measurements


def message_measurements(
    messages: Iterable[Mapping[str, Any]], *, window_start: str | datetime | None = None,
    window_end: str | datetime | None = None,
) -> list[Measurement]:  # fmt: skip
    """Return failure, negative-rating and unanswered rates per agent (``space_id``) over ``[start, end)``.

    The failure rate counts ``failed`` messages over all messages; the negative rate counts ``negative`` ratings over
    rated messages (``rating`` other than ``none``); the unanswered rate counts non-failed messages without SQL over
    non-failed messages. Each measurement's ``count`` is its denominator, for ``AlertRule.min_count``.
    """
    start, end = _time(window_start), _time(window_end)
    totals: dict[str, dict[str, int]] = {}
    for row in messages:
        agent = _text(row.get("space_id"))
        created = _time(row.get("created_at"))
        if (
            not agent
            or (start and (created is None or created < start))
            or (end and (created is None or created >= end))
        ):
            continue
        tally = totals.setdefault(agent, {"all": 0, "failed": 0, "rated": 0, "negative": 0, "unanswered": 0})
        failed = _flag(row.get("failed"))
        rating = _text(row.get("rating")).lower()
        tally["all"] += 1
        tally["failed"] += failed
        tally["rated"] += rating not in ("", "none")
        tally["negative"] += rating == "negative"
        tally["unanswered"] += not failed and not _flag(row.get("has_sql"))
    measurements: list[Measurement] = []
    for agent, tally in sorted(totals.items()):
        answered = tally["all"] - tally["failed"]
        for metric, part, whole, reason in (
            (FAILURE_RATE, tally["failed"], tally["all"], "no message"),
            (NEGATIVE_RATE, tally["negative"], tally["rated"], "no rated message"),
            (UNANSWERED_RATE, tally["unanswered"], answered, "no message that did not fail"),
        ):
            value = part / whole if whole else None
            measurements.append(_measurement(metric, agent, value, count=whole, detail={}, reason=reason))
    return measurements


def default_rules() -> tuple[AlertRule, ...]:
    """Return a starting rule for every metric; declare your own to change a threshold."""
    return (
        AlertRule("genie_pass_rate_drop", PASS_RATE_DROP, ">", 0.1),
        AlertRule("genie_new_bad", NEW_BAD, ">", 0),
        AlertRule("genie_sql_shape_changed", SQL_SHAPE_CHANGED, ">", 0, severity="info"),
        AlertRule("genie_failure_rate", FAILURE_RATE, ">", 0.2, min_count=10),
        AlertRule("genie_negative_rate", NEGATIVE_RATE, ">", 0.2, min_count=10),
        AlertRule("genie_unanswered_rate", UNANSWERED_RATE, ">", 0.2, min_count=10),
    )


def rules_from(items: Sequence[Mapping[str, Any]]) -> tuple[AlertRule, ...]:
    """Return the rules declared as mappings of :class:`AlertRule` fields (a JSON list, for instance)."""
    return tuple(AlertRule(**dict(item)) for item in items)


def genie_alerts(
    evaluations: Sequence[Evaluation], measurements: Sequence[Measurement], *, occurred_at: str = "", run_id: str = ""
) -> list[AlertEvent]:
    """Return one ``genie_quality`` alert per evaluation in the ``alert`` state, naming agent, revision and target.

    A message metric carries the revision and target of the same agent's latest benchmark run, when there is one.
    """
    details = {m.key: m.detail for m in measurements}
    latest = {m.subject: m.detail for m in measurements if m.detail.get("run_id")}
    events: list[AlertEvent] = []
    for e in evaluations:
        if e.state != ALERT:
            continue
        detail = details.get((e.metric, e.subject, e.segment)) or latest.get(e.subject) or {}
        revision, target = _text(detail.get("revision")), _text(detail.get("target"))
        named = f"Genie agent {e.subject}" + (f" revision {revision}" if revision else "")
        events.append(
            AlertEvent(
                kind=KIND,
                subject=f"{e.subject}:{e.metric}",
                message=f"{named}: {e.metric} = {e.value:.6g} breaches rule {e.rule} ({e.op} {e.threshold:g})",
                severity=e.severity,
                error_class=ERROR_CLASS,
                target=target,
                run_id=run_id or _text(detail.get("run_id")),
                occurred_at=occurred_at,
                details={
                    "agent": e.subject, "revision": revision, "target": target, "rule": e.rule, "metric": e.metric,
                    "value": e.value, "count": e.count,
                },
            )
        )  # fmt: skip
    return events


@dataclass(frozen=True)
class GenieReport:
    """Measurements, rule evaluations and fired alerts of one Genie quality check."""

    measurements: tuple[Measurement, ...]
    evaluations: tuple[Evaluation, ...]
    alerts: tuple[AlertEvent, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return the serializable form."""
        return {
            "alerts": [alert.to_dict() for alert in self.alerts],
            "evaluations": [evaluation.to_dict() for evaluation in self.evaluations],
            "measurements": [measurement.to_dict() for measurement in self.measurements],
        }

    def to_text(self) -> str:
        """Return one line per measurement and per alert."""
        lines = [
            f"{m.subject} {m.metric} = " + (f"{m.value:.6g} (n={m.count})" if m.value is not None else m.reason)
            for m in self.measurements
        ]
        lines += [f"ALERT [{alert.severity}] {alert.message}" for alert in self.alerts]
        return "\n".join(lines) if lines else "no Genie rows"


def monitor_genie(  # noqa: PLR0913 - the rows, the rules and the window
    messages: Iterable[Mapping[str, Any]] = (), benchmarks: Iterable[Mapping[str, Any]] = (),
    rules: Sequence[AlertRule] | None = None, *, window_start: str | datetime | None = None,
    window_end: str | datetime | None = None, run_id: str = "",
) -> GenieReport:  # fmt: skip
    """Measure the rows, evaluate ``rules`` (the defaults when ``None``) and return the alerts they fire."""
    measurements = benchmark_measurements(benchmarks) + message_measurements(
        messages, window_start=window_start, window_end=window_end
    )
    evaluations = evaluate(measurements, default_rules() if rules is None else rules)
    occurred = window_end.isoformat() if isinstance(window_end, datetime) else _text(window_end)
    alerts = genie_alerts(evaluations, measurements, occurred_at=occurred, run_id=run_id)
    return GenieReport(tuple(measurements), tuple(evaluations), tuple(alerts))


__all__ = [
    "KIND",
    "METRICS",
    "GenieReport",
    "benchmark_measurements",
    "default_rules",
    "genie_alerts",
    "message_measurements",
    "monitor_genie",
    "rules_from",
    "sql_shape",
]

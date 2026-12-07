"""Genie quality and drift monitor: measurements, default rules and alerts over synthetic usage rows."""

from __future__ import annotations

from typing import Any

import pytest

from bricksmith.monitor import AlertRule
from bricksmith.monitor.genie import (
    FAILURE_RATE,
    KIND,
    NEGATIVE_RATE,
    NEW_BAD,
    PASS_RATE,
    PASS_RATE_DROP,
    SQL_SHAPE_CHANGED,
    UNANSWERED_RATE,
    benchmark_measurements,
    default_rules,
    message_measurements,
    monitor_genie,
    rules_from,
    sql_shape,
)
from bricksmith.ops import AlertNotifier


class _Inbox:
    name = "inbox"

    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []

    def deliver(self, payload: Any) -> None:  # noqa: ANN401 - the bounded payload
        self.payloads.append(dict(payload))


def _bench(  # noqa: PLR0913 - one keyword per synthetic column
    run: str, at: str, verdicts: dict[str, str], *, revision: str, sql: dict[str, str] | None = None,
    regressions: tuple[str, ...] = (), agent: str = "sales",
) -> list[dict[str, Any]]:  # fmt: skip
    return [
        {
            "space": agent,
            "space_id": "01f0",
            "run_id": run,
            "run_at": at,
            "status": "DONE",
            "question": q,
            "verdict": v,
            "sql": (sql or {}).get(q),
            "revision": revision,
            "target": "prod",
            "regression": q in regressions,
        }
        for q, v in verdicts.items()
    ]


def _by(measurements: list, metric: str, agent: str = "sales") -> Any:  # noqa: ANN401 - one Measurement
    return next(m for m in measurements if m.metric == metric and m.subject == agent)


def test_pass_rate_drop_over_threshold_raises_one_alert_naming_agent_and_revision() -> None:
    rows = _bench("r1", "2026-12-01T00:00:00Z", {"q1": "pass", "q2": "pass", "q3": "pass", "q4": "pass"}, revision="a1")
    rows += _bench(
        "r2", "2026-12-02T00:00:00Z", {"q1": "pass", "q2": "fail", "q3": "pass", "q4": "fail"}, revision="b2",
        regressions=("q2", "q4"),
    )  # fmt: skip
    rule = AlertRule("drop", PASS_RATE_DROP, ">", 0.25)
    report = monitor_genie(benchmarks=rows, rules=[rule])
    assert len(report.alerts) == 1
    alert = report.alerts[0]
    assert alert.kind == KIND
    assert alert.target == "prod"
    assert alert.details["agent"] == "sales"
    assert alert.details["revision"] == "b2"
    assert alert.details["value"] == pytest.approx(0.5)
    assert "sales" in alert.message
    assert "b2" in alert.message
    inbox = _Inbox()
    records = AlertNotifier([inbox]).notify(alert)
    assert [record.status for record in records] == ["delivered"]
    assert inbox.payloads[0]["details"]["revision"] == "b2"


def test_drop_under_threshold_and_first_run_raise_nothing() -> None:
    first = _bench("r1", "2026-12-01T00:00:00Z", {"q1": "pass", "q2": "fail"}, revision="a1")
    report = monitor_genie(benchmarks=first, rules=[AlertRule("drop", PASS_RATE_DROP, ">", 0.1)])
    assert report.alerts == ()
    assert [e.state for e in report.evaluations] == ["unavailable"]
    second = first + _bench("r2", "2026-12-02T00:00:00Z", {"q1": "pass", "q2": "fail"}, revision="a2")
    assert monitor_genie(benchmarks=second, rules=[AlertRule("drop", PASS_RATE_DROP, ">", 0.1)]).alerts == ()


def test_benchmark_metrics_use_the_latest_run_and_exclude_review() -> None:
    rows = _bench("r2", "2026-12-02T00:00:00Z", {"q1": "pass", "q2": "fail", "q3": "review"}, revision="b",
                  sql={"q1": "SELECT a FROM t WHERE x = 'EU'", "q2": "SELECT sum(b) FROM t"},
                  regressions=("q2",))  # fmt: skip
    rows += _bench("r1", "2026-12-01T00:00:00Z", {"q1": "pass", "q2": "pass"}, revision="a",
                   sql={"q1": "select a  from t where x = 'US'", "q2": "SELECT b FROM t"})  # fmt: skip
    measured = benchmark_measurements(rows)
    assert _by(measured, PASS_RATE).value == pytest.approx(0.5)
    assert _by(measured, PASS_RATE).count == 2
    assert _by(measured, PASS_RATE_DROP).value == pytest.approx(0.5)
    assert _by(measured, NEW_BAD).value == 1
    assert _by(measured, SQL_SHAPE_CHANGED).value == 1
    assert _by(measured, SQL_SHAPE_CHANGED).count == 2
    assert _by(measured, PASS_RATE).detail["revision"] == "b"


def test_sql_shape_ignores_literals_and_spacing_but_not_structure() -> None:
    assert sql_shape("SELECT a FROM t WHERE y = 2024 AND x = 'it''s';") == sql_shape(
        "select a  from t where y = 7 and x = 'b'"
    )
    assert sql_shape("SELECT a FROM t1") != sql_shape("SELECT a FROM t2")
    assert sql_shape("SELECT sum(a) FROM t") != sql_shape("SELECT avg(a) FROM t")


def _message(agent: str, at: str, *, failed: bool = False, rating: str = "none", has_sql: bool = True) -> dict:
    return {"space_id": agent, "created_at": at, "failed": failed, "rating": rating, "has_sql": has_sql}


def test_message_rates_per_agent_inside_the_window() -> None:
    rows = [
        _message("s1", "2026-12-01T10:00:00", failed=True),
        _message("s1", "2026-12-01T11:00:00", rating="negative"),
        _message("s1", "2026-12-01T12:00:00", rating="positive", has_sql=False),
        _message("s1", "2026-12-01T13:00:00"),
        _message("s1", "2026-11-01T13:00:00", failed=True),
    ]
    measured = message_measurements(rows, window_start="2026-12-01", window_end="2026-12-02")
    assert _by(measured, FAILURE_RATE, "s1").value == pytest.approx(0.25)
    assert _by(measured, FAILURE_RATE, "s1").count == 4
    assert _by(measured, NEGATIVE_RATE, "s1").value == pytest.approx(0.5)
    assert _by(measured, UNANSWERED_RATE, "s1").value == pytest.approx(1 / 3)


def test_default_rules_guard_thin_windows_and_text_flags_parse() -> None:
    rows = [_message("s1", "2026-12-01T10:00:00", failed="true") for _ in range(3)]  # type: ignore[arg-type]
    report = monitor_genie(messages=rows)
    failure = next(e for e in report.evaluations if e.metric == FAILURE_RATE)
    assert failure.state == "insufficient_count"
    assert report.alerts == ()
    many = [_message("s1", f"2026-12-01T10:{i:02d}:00", failed=i < 5) for i in range(12)]
    fired = monitor_genie(messages=many).alerts
    assert [alert.details["metric"] for alert in fired] == [FAILURE_RATE]
    assert {rule.metric for rule in default_rules()} >= {PASS_RATE_DROP, NEW_BAD, SQL_SHAPE_CHANGED}


def test_message_alert_carries_the_revision_of_the_same_agent() -> None:
    bench = _bench("r1", "2026-12-01T00:00:00Z", {"q1": "pass"}, revision="c3", agent="s1")
    many = [_message("s1", f"2026-12-01T10:{i:02d}:00", failed=True) for i in range(10)]
    rules = rules_from([{"name": "fail", "metric": FAILURE_RATE, "op": ">", "threshold": 0.5}])
    (alert,) = monitor_genie(messages=many, benchmarks=bench, rules=rules).alerts
    assert alert.details["revision"] == "c3"
    assert "revision c3" in alert.message

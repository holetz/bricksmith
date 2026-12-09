"""Boundary rules over synthetic SQL, scopes and governance grants."""

from __future__ import annotations

import itertools

import pytest

from bricksmith.consumption import (
    Consumer,
    KindConfig,
    analyze_sql,
    check_consumer,
    check_readers,
    in_scope,
    parse_config,
    run_check,
    semantic_consumers,
)
from bricksmith.errors import ConfigError
from bricksmith.governance.config import parse_config as parse_governance

SCOPES = KindConfig(scopes=("serve.panels",))


def _dashboard(*queries: tuple[str, str]) -> Consumer:
    return Consumer(id="sales.py:board", kind="dashboard", queries=queries)


def _rules(verdict_findings: tuple) -> set[str]:
    return {finding.rule for finding in verdict_findings}


def test_simple_select_in_scope_passes() -> None:
    consumer = _dashboard(("orders", "SELECT region, total FROM {{serve.panels.orders}} WHERE total > 0"))
    assert check_consumer(consumer, SCOPES).verdict == "passed"


def test_table_outside_scope_fails() -> None:
    verdict = check_consumer(_dashboard(("raw", "SELECT id FROM raw.sales.orders")), SCOPES)
    assert verdict.verdict == "failed"
    assert _rules(verdict.findings) == {"consumption.out_of_scope"}


def test_scope_is_a_prefix_not_a_substring() -> None:
    assert in_scope("serve.panels.orders", ["serve.panels"])
    assert in_scope("SERVE.PANELS.ORDERS", ["serve.panels"])
    assert not in_scope("SERVE.PANELS", ["serve.panels"])  # two parts name no catalog: not proven in scope
    assert not in_scope("serve.panels_extra.orders", ["serve.panels"])


ROUND_SIX = KindConfig(scopes=("main.ok",))


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a FROM main.ok",
        "SELECT a FROM `main.ok`.t",
        "SELECT a FROM main.`ok.t`",
        "SELECT a FROM main.ok.t.x",
        "SELECT a FROM IDENTIFIER('`main.ok`.t')",
    ],
)
def test_a_name_whose_parts_cannot_be_counted_under_the_scope_is_not_verified(sql: str) -> None:
    config = parse_config({"dashboards": [], "dashboard": {"scopes": ["main.ok"]}})
    report = run_check(config, [_dashboard(("d", sql))])
    (verdict,) = report.verdicts
    assert verdict.verdict == "not_verified"
    assert verdict.unresolved
    assert report.ok is False


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT a FROM main.ok.t", "passed"),
        ("SELECT a FROM `main`.`ok`.`t`", "passed"),
        ("SELECT a FROM MAIN.OK.T", "passed"),
        ("SELECT a AS `x.y` FROM main.ok.t", "passed"),
        ("SELECT a FROM ok.t", "failed"),
        ("SELECT a FROM raw.x.y", "failed"),
        ("SELECT a FROM main.okx.t", "failed"),
    ],
)
def test_three_counted_parts_place_a_name(sql: str, expected: str) -> None:
    assert check_consumer(_dashboard(("d", sql)), ROUND_SIX).verdict == expected


def test_scopes_of_one_two_and_three_parts_place_three_part_names() -> None:
    assert in_scope("main.ok.t", ["main"])
    assert in_scope("main.ok.t", ["main.ok"])
    assert in_scope("main.ok.t", ["main.ok.t"])
    for name in ("main", "main.ok", "ok.t", "t", "main.ok.t.x", "`main.ok`.t"):
        assert not in_scope(name, ["main", "main.ok", "main.ok.t"])


def test_literal_tables_with_two_parts_are_not_verified() -> None:
    consumer = Consumer(id="m", kind="semantic_model", tables=("serve.panels",))
    verdict = check_consumer(consumer, SCOPES)
    assert verdict.verdict == "not_verified"
    assert verdict.unresolved


def _old_in_scope(table: str, scopes: list[str]) -> bool:
    name = table.lower()
    return any(name == scope.lower() or name.startswith(scope.lower() + ".") for scope in scopes)


_PARTS = ("main", "ok", "t", "`ok.t`", "`main.ok`", "OK", "x")


@pytest.mark.parametrize("scope", ["main", "main.ok", "main.ok.t", "ok", "ok.t"])
def test_nothing_the_old_textual_rule_failed_passes_or_weakens(scope: str) -> None:
    kind = KindConfig(scopes=(scope,))
    for size in range(1, 5):
        for parts in itertools.product(_PARTS, repeat=size):
            name = ".".join(parts)
            sql = f"SELECT a FROM {name}"  # noqa: S608 - synthetic SQL, only read offline
            verdict = check_consumer(_dashboard(("d", sql)), kind).verdict
            if not _old_in_scope(name.replace("`", ""), [scope]):
                assert verdict == "failed", name
            elif verdict == "passed":
                assert size == 3, name
                assert not any("`" in part and "." in part for part in parts), name


def test_join_and_aggregation_fail() -> None:
    sql = "SELECT a.x, SUM(b.y) FROM serve.panels.a a JOIN serve.panels.b b ON a.k = b.k GROUP BY a.x"
    verdict = check_consumer(_dashboard(("joined", sql)), SCOPES)
    assert _rules(verdict.findings) == {"consumption.join", "consumption.aggregation"}


def test_comma_list_and_union_count_as_joins() -> None:
    assert analyze_sql("SELECT 1 FROM a.b.c, a.b.d").joins == ("FROM list",)
    assert analyze_sql("SELECT x FROM a.b.c UNION ALL SELECT x FROM a.b.d").joins == ("UNION",)


def test_keywords_in_comments_strings_and_quotes_are_ignored() -> None:
    sql = "SELECT `group by` AS g, 'a JOIN b' AS s FROM serve.panels.t -- SUM(x) JOIN y"
    facts = analyze_sql(sql)
    assert facts.joins == ()
    assert facts.aggregations == ()


def test_window_function_is_aggregation() -> None:
    assert analyze_sql("SELECT x, row_number() OVER (ORDER BY x) FROM serve.panels.t").aggregations == ("OVER",)


def test_missing_scopes_fail_with_their_own_rule() -> None:
    verdict = check_consumer(_dashboard(("d", "SELECT 1 FROM serve.panels.t")), KindConfig())
    assert _rules(verdict.findings) == {"consumption.no_scopes"}


def test_task_sources_are_not_verified_never_passed() -> None:
    consumer = Consumer(
        id="space",
        kind="genie_space",
        tables=("serve.panels.t",),
        unverified=("source task 'x' has no table name offline",),
    )
    verdict = check_consumer(consumer, KindConfig(scopes=("serve.panels",)))
    assert verdict.verdict == "not_verified"
    assert verdict.reasons


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM read_files('/Volumes/main/raw/x')",
        "SELECT * FROM IDENTIFIER(:table_name)",
        "SELECT 1 AS total",
        "SELECT * FROM serve.panels.t WHERE k IN (SELECT k FROM read_files('/Volumes/main/raw/x'))",
    ],
)
def test_unresolved_reads_are_not_verified_and_fail_the_report(sql: str) -> None:
    config = parse_config({"dashboards": [], "dashboard": {"scopes": ["serve.panels"]}})
    report = run_check(config, [_dashboard(("d", sql))])
    (verdict,) = report.verdicts
    assert verdict.verdict == "not_verified"
    assert verdict.unresolved
    assert verdict.reasons == verdict.unresolved
    assert report.ok is False
    assert verdict.to_dict()["unresolved"] == list(verdict.unresolved)


def test_literal_identifier_and_ref_are_resolved_then_checked() -> None:
    inside = analyze_sql("SELECT a FROM IDENTIFIER('serve.panels.t') -- IDENTIFIER('main.raw.secret')")
    assert inside.tables == ("serve.panels.t",)
    assert inside.unresolved == ()
    assert check_consumer(_dashboard(("d", "SELECT a FROM IDENTIFIER('serve.panels.t')")), SCOPES).verdict == "passed"
    for sql in ("SELECT * FROM IDENTIFIER('main.raw.secret')", "SELECT * FROM {{ref:main.raw.secret}}"):
        verdict = check_consumer(_dashboard(("d", sql)), SCOPES)
        assert verdict.verdict == "failed"
        assert _rules(verdict.findings) == {"consumption.out_of_scope"}
        assert not verdict.unresolved


def test_an_unresolved_read_beside_a_violation_is_listed_on_the_failure() -> None:
    verdict = check_consumer(_dashboard(("d", "SELECT a FROM main.raw.secret, read_files('/v')")), SCOPES)
    assert verdict.verdict == "failed"
    assert _rules(verdict.findings) == {"consumption.out_of_scope"}
    assert verdict.unresolved == ("dataset 'd' reads read_files(...), which the check cannot resolve offline",)


GOVERNANCE = parse_governance(
    {
        "version": 1,
        "resource": [
            {"object": "serve", "kind": "catalog", "grants": [{"principal": "analysts", "privileges": ["SELECT"]}]},
            {
                "object": "raw.sales",
                "kind": "schema",
                "grants": [{"principal": "etl", "privileges": ["ALL PRIVILEGES"]}],
            },
        ],
    }
)


def test_readers_covered_by_a_grant_above_the_scope_pass() -> None:
    verdict = check_readers("dashboard", KindConfig(scopes=("serve.panels",), readers=("analysts",)), GOVERNANCE)
    assert verdict is not None
    assert verdict.verdict == "passed"


def test_reader_without_a_grant_fails() -> None:
    verdict = check_readers(
        "dashboard", KindConfig(scopes=("serve.panels",), readers=("analysts", "guests")), GOVERNANCE
    )
    assert verdict is not None
    assert verdict.verdict == "failed"
    assert [finding.rule for finding in verdict.findings] == ["consumption.reader_access"]
    assert "guests" in verdict.findings[0].message


def test_no_governance_file_is_not_verified() -> None:
    verdict = check_readers("dashboard", KindConfig(scopes=("a",), readers=("analysts",)), None)
    assert verdict is not None
    assert verdict.verdict == "not_verified"


def test_kind_without_readers_is_skipped() -> None:
    assert check_readers("dashboard", SCOPES, GOVERNANCE) is None


def test_semantic_models_and_report_totals() -> None:
    config = parse_config(
        {
            "semantic_model": {
                "scopes": ["serve.panels"],
                "model": [{"name": "good", "tables": ["serve.panels.a"]}, {"name": "bad", "tables": ["raw.x.y"]}],
            }
        }
    )
    report = run_check(config, semantic_consumers(config))
    assert not report.ok
    assert [item.verdict for item in report.verdicts] == ["passed", "failed"]
    assert report.to_dict()["counts"] == {"passed": 1, "failed": 1, "not_verified": 0}
    assert "consumption.out_of_scope" in report.to_text()


def test_config_rejects_unknown_keys_and_bad_shapes() -> None:
    with pytest.raises(ConfigError, match="unknown key"):
        parse_config({"dashboard": {"scope": ["a"]}})
    with pytest.raises(ConfigError, match="list of non-empty strings"):
        parse_config({"dashboard": {"scopes": "a"}})
    with pytest.raises(ConfigError, match="declared twice"):
        parse_config({"semantic_model": {"model": [{"name": "m", "tables": []}, {"name": "m", "tables": []}]}})
    with pytest.raises(ConfigError, match="governance"):
        parse_config({"governance": 3})

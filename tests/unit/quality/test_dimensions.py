"""Declared quality dimensions over synthetic declarations: parsing, evidence states, deadlines, probes."""

from __future__ import annotations

import datetime as dt
import json
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ConfigError
from bricksmith.quality import dimensions as dims

if TYPE_CHECKING:
    from pathlib import Path

TODAY = dt.date(2026, 12, 5)


def table(**more: Any) -> dict[str, Any]:  # noqa: ANN401 - TOML values
    base: dict[str, Any] = {
        "dimensions": ["completeness", "timeliness", "traceability"],
        "evidence": [
            {"id": "c1", "dimension": "completeness", "kind": "check", "ref": "no_nulls", "dataset": "sales"},
            {"id": "t1", "dimension": "timeliness", "kind": "freshness", "ref": "sales_fresh", "max_age_days": 2},
        ],
    }
    return {**base, **more}


def test_parse_reads_a_declaration() -> None:
    found = dims.parse(table(deadlines={"sales": "2026-12-01"}, ledger="ledger.json"))
    assert found.dimensions == ("completeness", "timeliness", "traceability")
    assert [e.id for e in found.evidence] == ["c1", "t1"]
    assert found.evidence[1].max_age_days == 2
    assert found.deadlines == {"sales": dt.date(2026, 12, 1)}
    assert found.ledger == "ledger.json"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"surprise": 1}, "unknown keys: surprise"),
        ({"dimensions": []}, "non-empty list"),
        ({"dimensions": ["a", "a"]}, "must not repeat"),
        ({"evidence": "x"}, "array of tables"),
        ({"evidence": [{"dimension": "nope", "kind": "check", "ref": "r"}]}, "undeclared dimension"),
        ({"evidence": [{"dimension": "completeness", "kind": "magic", "ref": "r"}]}, "kind must be one of"),
        ({"evidence": [{"dimension": "completeness", "kind": "check"}]}, "ref must be"),
        ({"evidence": [{"dimension": "completeness", "kind": "check", "ref": "r", "x": 1}]}, "unknown keys: x"),
        (
            {"evidence": [{"dimension": "completeness", "kind": "check", "ref": "r", "max_age_days": -1}]},
            "max_age_days",
        ),
        ({"evidence": ["text"]}, "must be a table"),
        ({"deadlines": {"sales": "soon"}}, "YYYY-MM-DD"),
        ({"deadlines": []}, "table of dataset"),
        ({"ledger": 3}, "file path"),
    ],
)
def test_parse_refuses(change: dict[str, Any], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        dims.parse(table(**change))


def test_parse_refuses_a_repeated_evidence_id() -> None:
    row = {"id": "x", "dimension": "completeness", "kind": "check", "ref": "r"}
    with pytest.raises(ConfigError, match="repeated: evidence #1, #2"):
        dims.parse(table(evidence=[row, row]))


def observed(**by_ref: dims.Observation | None) -> Any:  # noqa: ANN401
    return lambda e: by_ref.get(e.ref)


def test_each_evidence_state_and_the_rollup() -> None:
    decl = dims.parse(table())
    old = TODAY - dt.timedelta(days=9)
    rows = {r.name: r for r in dims.evaluate(decl, observed(no_nulls=dims.Observation("pass", TODAY)), TODAY)}
    assert rows["completeness"].state == dims.PROVEN
    assert rows["timeliness"].state == dims.MISSING
    assert rows["traceability"].state == dims.UNCOVERED

    stale = dims.evaluate(decl, observed(sales_fresh=dims.Observation("pass", old)), TODAY)
    assert stale[1].state == dims.STALE
    assert "older than 2 days" in stale[1].evidence[0].reason

    failing = dims.evaluate(decl, observed(sales_fresh=dims.Observation("fail", TODAY)), TODAY)
    assert failing[1].state == dims.FAILING
    assert failing[1].gaps[0].evidence.id == "t1"

    edge = dims.evaluate(decl, observed(sales_fresh=dims.Observation("pass", TODAY - dt.timedelta(days=2))), TODAY)
    assert edge[1].state == dims.PROVEN
    undated = dims.evaluate(decl, observed(sales_fresh=dims.Observation("pass", None)), TODAY)
    assert undated[1].state == dims.STALE
    odd = dims.evaluate(decl, observed(sales_fresh=dims.Observation("maybe", TODAY)), TODAY)
    assert odd[1].state == dims.MISSING


def test_a_dimension_takes_its_heaviest_evidence() -> None:
    rows = [
        {"id": "a", "dimension": "completeness", "kind": "check", "ref": "a"},
        {"id": "b", "dimension": "completeness", "kind": "check", "ref": "b"},
    ]
    decl = dims.parse({"dimensions": ["completeness"], "evidence": rows})
    seen = observed(a=dims.Observation("pass", TODAY), b=dims.Observation("fail", TODAY))
    only = dims.evaluate(decl, seen, TODAY)[0]
    assert only.state == dims.FAILING
    assert [g.evidence.id for g in only.gaps] == ["b"]
    assert [e["state"] for e in only.payload()["evidence"]] == ["proven", "failing"]


def test_a_deadline_marks_unproven_evidence_overdue() -> None:
    decl = dims.parse(table(deadlines={"sales": "2026-12-01"}))
    late = dims.evaluate(decl, observed(), TODAY)[0].evidence[0]
    assert late.overdue
    assert "deadline 2026-12-01 passed" in late.reason
    early = dims.evaluate(decl, observed(), dt.date(2026, 12, 1))[0].evidence[0]
    assert not early.overdue
    proven = dims.evaluate(decl, observed(no_nulls=dims.Observation("pass", TODAY)), TODAY)[0].evidence[0]
    assert not proven.overdue


def test_the_ledger_probe_reads_outcomes_and_documents(tmp_path: Path) -> None:
    (tmp_path / "policy.md").write_text("retention policy")
    (tmp_path / "ledger.json").write_text(
        json.dumps(
            [
                {"ref": "no_nulls", "status": "fail", "at": "2026-12-01"},
                {"ref": "no_nulls", "status": "pass", "at": "2026-12-04"},
                {"ref": "bad_date", "status": "pass", "at": "yesterday"},
                {"ref": "bad_status", "status": "green", "at": "2026-12-04"},
                "junk",
            ]
        )
    )
    decl = dims.parse(
        {
            "dimensions": ["completeness", "traceability"],
            "ledger": "ledger.json",
            "evidence": [
                {"id": "n", "dimension": "completeness", "kind": "check", "ref": "no_nulls"},
                {"id": "b", "dimension": "completeness", "kind": "check", "ref": "bad_date"},
                {"id": "s", "dimension": "completeness", "kind": "check", "ref": "bad_status"},
                {"id": "d", "dimension": "traceability", "kind": "document", "ref": "policy.md"},
                {"id": "m", "dimension": "traceability", "kind": "document", "ref": "absent.md"},
                {"id": "o", "dimension": "traceability", "kind": "document", "ref": "../outside.md"},
            ],
        }
    )
    rows = {r.evidence.id: r for d in dims.evaluate(decl, dims.ledger_probe(decl, tmp_path)) for r in d.evidence}
    assert rows["n"].state == dims.PROVEN
    assert rows["n"].observed == dt.date(2026, 12, 4)
    assert rows["n"].source == "ledger.json"
    assert rows["b"].state == dims.MISSING
    assert rows["s"].state == dims.MISSING
    assert rows["d"].state == dims.PROVEN
    assert rows["d"].source == "policy.md"
    assert rows["m"].state == dims.MISSING
    assert rows["o"].state == dims.MISSING


def test_a_missing_or_broken_ledger_means_missing_not_an_error(tmp_path: Path) -> None:
    decl = dims.parse(table(ledger="ledger.json"))
    assert dims.evaluate(decl, dims.ledger_probe(decl, tmp_path), TODAY)[0].state == dims.MISSING
    (tmp_path / "ledger.json").write_text("{not json")
    assert dims.evaluate(decl, dims.ledger_probe(decl, tmp_path), TODAY)[0].state == dims.MISSING
    outside = dims.parse(table(ledger="../ledger.json"))
    assert dims.evaluate(outside, dims.ledger_probe(outside, tmp_path), TODAY)[0].state == dims.MISSING


def test_gap_text_names_the_dimension_and_the_evidence() -> None:
    decl = dims.parse(table(deadlines={"sales": "2026-12-01"}))
    gap = dims.evaluate(decl, observed(), TODAY)[0].gaps[0]
    title, problem = dims.gap_text("completeness", gap)
    assert title == "Close the completeness gap: no_nulls"
    assert "dataset `sales`" in problem
    assert "deadline" in problem
    title, problem = dims.gap_text("traceability", None)
    assert title == "Cover the traceability quality dimension"
    assert "no declared evidence" in problem

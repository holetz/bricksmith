"""Triaged Genie feedback turned into declaration proposals, written by parsed position, and the thumbs-down backlog."""

from __future__ import annotations

import textwrap
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.dab import genie_feedback as feedback
from bricksmith.dab.genie import Benchmark, ExampleSql, GenieSpaceSpec, load_specs
from bricksmith.dab.jobs import Findings
from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from pathlib import Path

SPEC = GenieSpaceSpec(
    key="sales",
    title="Sales",
    warehouse_id="w",
    instructions=("Revenue is in USD.",),
    benchmarks=(Benchmark("How many orders?", "SELECT COUNT(*) FROM c.s.orders"),),
)

DECLARATION = textwrap.dedent(
    '''\
    """Sales agent, written by hand."""

    from bricksmith.dab.genie import Benchmark, GenieSpaceSpec

    # The sales agent.
    SALES = GenieSpaceSpec(
        key="sales",
        title="Sales",
        warehouse_id="w",
        instructions=("Revenue is in USD.",),
        benchmarks=(
            Benchmark("How many orders?", "SELECT COUNT(*) FROM c.s.orders"),
        ),
    )
    '''
)


def log_row(message: str, **over: Any) -> dict[str, Any]:  # noqa: ANN401 - one row's values
    row = {"at": "2026-01-01T10:00:00+00:00", "space": "sp1", "conversation": "c1", "message": message,
           "class": "join", "decision": "fix", "note": "", "spec": "", "by": "r", "question": "Revenue by region?",
           "sql": "SELECT region, SUM(amount) FROM c.s.orders GROUP BY region", "instruction": ""}  # fmt: skip
    return {**row, **over}


def test_a_corrected_sql_becomes_a_benchmark_and_an_example() -> None:
    found = feedback.propose(SPEC, [log_row("m1")], "sp1")
    assert [(p.kind, p.message) for p in found.proposals] == [("benchmark", "m1"), ("example", "m1")]
    sql = "SELECT region, SUM(amount) FROM c.s.orders GROUP BY region"
    assert found.proposals[0].value == Benchmark("Revenue by region?", sql)
    assert found.proposals[1].value == ExampleSql("Revenue by region?", sql)
    assert found.skipped == ()
    assert "Benchmark(" in found.to_text()
    assert found.to_dict()["proposals"][0]["field"] == "benchmarks"


def test_only_one_benchmark_for_a_class_that_is_not_about_the_query_shape() -> None:
    found = feedback.propose(SPEC, [log_row("m1", **{"class": "business-logic"})], "sp1")
    assert [p.kind for p in found.proposals] == ["benchmark"]


def test_the_latest_triage_wins_and_other_spaces_and_decisions_are_ignored() -> None:
    rows = [
        log_row("m1"),
        log_row("m1", at="2026-01-02T10:00:00+00:00", decision="discard"),
        log_row("m2", space="sp2"),
        log_row("m3", decision="backlog"),
    ]
    assert feedback.propose(SPEC, rows, "sp1").proposals == ()


def test_an_instruction_line_is_proposed_once_and_duplicates_are_skipped() -> None:
    rows = [
        log_row("m1", sql="", instruction="Margin is net of returns."),
        log_row("m2", sql="", instruction="Revenue is in USD."),
        log_row("m3", question="How many orders?", sql="SELECT 1", **{"class": "filter-value"}),
    ]
    found = feedback.propose(SPEC, rows, "sp1")
    assert [(p.kind, p.value) for p in found.proposals] == [
        ("instruction", "Margin is net of returns."),
        ("example", ExampleSql("How many orders?", "SELECT 1")),
    ]
    assert [s.reason for s in found.skipped] == [
        "the instruction line is already declared",
        "the question is already a benchmark",
    ]


def test_triage_without_a_fix_or_with_a_class_no_declaration_fixes_is_skipped() -> None:
    rows = [
        log_row("m1", sql="", instruction=""),
        log_row("m2", **{"class": "missing-data"}),
        log_row("m3", question=""),
    ]
    reasons = {s.message: s.reason for s in feedback.propose(SPEC, rows, "sp1").skipped}
    assert reasons == {
        "m1": "the triage carries no corrected SQL and no instruction line",
        "m2": "class missing-data is not fixed in the declaration",
        "m3": "the corrected SQL has no question",
    }


def test_rows_of_the_shared_feedback_table_propose_the_same() -> None:
    table = [
        {"space_id": "sp1", "message_id": "m1", "source": "rating", "rating": "negative"},
        {"space_id": "sp1", "conversation_id": "c1", "message_id": "m1", "source": "triage", "triage_class": "join",
         "decision": "fix", "recorded_at": datetime(2026, 1, 1, tzinfo=UTC), "question": "Revenue by region?",
         "corrected_sql": "SELECT region, SUM(amount) FROM c.s.orders GROUP BY region", "instruction": None},
    ]  # fmt: skip
    assert feedback.propose(SPEC, table, "sp1") == feedback.propose(SPEC, [log_row("m1")], "sp1")


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "sales.py"
    path.write_text(text, encoding="utf-8")
    return path


def loaded(path: Path) -> GenieSpaceSpec:
    findings = Findings()
    specs = load_specs(path.parent, [path.name], findings)
    assert findings.items == []
    return specs[0]


def test_apply_inserts_into_the_hand_written_file_and_keeps_it(tmp_path: Path) -> None:
    path = write(tmp_path, DECLARATION)
    rows = [log_row("m1"), log_row("m2", sql="", instruction="Margin is net of returns.")]
    found = feedback.propose(SPEC, rows, "sp1")
    text = feedback.apply_to_file(path, SPEC, found.proposals)
    assert path.read_text(encoding="utf-8") == text
    assert "# The sales agent." in text
    assert "from bricksmith.dab.genie import ExampleSql\n" in text
    assert loaded(path) == feedback.expected_spec(SPEC, found.proposals)
    assert feedback.propose(loaded(path), rows, "sp1").proposals == ()


def test_apply_adds_an_absent_field_and_fills_an_empty_tuple(tmp_path: Path) -> None:
    source = textwrap.dedent(
        """\
        from bricksmith.dab.genie import Benchmark, ExampleSql, GenieSpaceSpec

        SALES = GenieSpaceSpec(key="sales", title="Sales", warehouse_id="w", examples=())
        """
    )
    path = write(tmp_path, source)
    spec = GenieSpaceSpec(key="sales", title="Sales", warehouse_id="w")
    found = feedback.propose(spec, [log_row("m1")], "sp1")
    feedback.apply_to_file(path, spec, found.proposals)
    assert loaded(path) == feedback.expected_spec(spec, found.proposals)


def test_apply_refuses_a_field_that_is_not_a_tuple_literal_and_writes_nothing(tmp_path: Path) -> None:
    source = DECLARATION.replace(
        '    benchmarks=(\n        Benchmark("How many orders?", "SELECT COUNT(*) FROM c.s.orders"),\n    ),',
        "    benchmarks=BENCHMARKS,",
    ).replace("# The sales agent.", 'BENCHMARKS = (Benchmark("How many orders?", "SELECT COUNT(*) FROM c.s.orders"),)')
    path = write(tmp_path, source)
    with pytest.raises(ValidationError, match="not a tuple literal"):
        feedback.apply_to_file(path, SPEC, feedback.propose(SPEC, [log_row("m1")], "sp1").proposals)
    assert path.read_text(encoding="utf-8") == source


def test_apply_refuses_when_the_edited_file_declares_something_else(tmp_path: Path) -> None:
    path = write(tmp_path, DECLARATION + 'SALES = SALES.__class__(**{**SALES.__dict__, "title": "Other"})\n')
    with pytest.raises(ValidationError, match="cannot be written"):
        feedback.apply_to_file(path, SPEC, feedback.propose(SPEC, [log_row("m1")], "sp1").proposals)


def test_find_declaration_names_the_file_of_the_agent(tmp_path: Path) -> None:
    write(tmp_path, DECLARATION)
    name, spec = feedback.find_declaration(tmp_path, ["sales.py"], "sales")
    assert (name, spec) == ("sales.py", SPEC)
    with pytest.raises(ValidationError, match="'stock'"):
        feedback.find_declaration(tmp_path, ["sales.py"], "stock")


def test_the_thumbs_down_backlog_counts_untriaged_negatives_with_their_age() -> None:
    now = datetime(2026, 1, 11, tzinfo=UTC)
    messages = [
        {"space_id": "sp1", "message_id": "m1", "rating": "negative", "created_at": "2026-01-01T00:00:00Z"},
        {"space_id": "sp1", "message_id": "m2", "rating": "negative", "created_at": "2026-01-09T00:00:00Z"},
        {"space_id": "sp1", "message_id": "m3", "rating": "negative", "created_at": "2026-01-10T00:00:00Z"},
        {"space_id": "sp1", "message_id": "m4", "rating": "positive", "created_at": "2026-01-01T00:00:00Z"},
        {"space_id": "sp2", "message_id": "m5", "rating": "NEGATIVE", "created_at": None},
    ]
    found = feedback.thumbs_down_backlog(messages, [log_row("m3")], now=now, max_age_days=7)
    assert [item.to_dict() for item in found] == [
        {"space_id": "sp1", "open": 2, "oldest_days": 10.0, "over_limit": 1},
        {"space_id": "sp2", "open": 1, "oldest_days": None, "over_limit": 0},
    ]
    assert feedback.thumbs_down_backlog(messages, [], now=now)[0].over_limit == 0

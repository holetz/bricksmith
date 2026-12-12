"""Impact classification over a synthetic store and a synthetic surface."""

from __future__ import annotations

from typing import Any

from bricksmith.platformkb.impact import build_report, classify, newest_runtime
from bricksmith.platformkb.model import Record
from bricksmith.platformkb.surface import SurfaceItem
from bricksmith.platformkb.triage import TriageEntry

COST = SurfaceItem(
    "system.billing.attributed_cost",
    "system-table",
    "ga",
    ("attributed cost system table", "system.billing.attributed_cost"),
    ("bricksmith.dab.genie_cost",),
)
RUNTIME = SurfaceItem("runtime:15.4", "runtime", "ga", ("databricks runtime 15.4",), ("bricksmith.toml",))
SURFACE = (COST, RUNTIME)


def record(rid: str, title: str, **fields: str | tuple[str, ...] | None) -> Record:
    values: dict[str, Any] = {
        "stage": "unspecified",
        "categories": (),
        "excerpt": "",
        "runtime": None,
        "published": "2026-12-08",
    } | fields
    return Record(
        rid,
        "notes",
        title,
        f"https://example.org/{rid}",
        values["published"],
        values["categories"],
        values["stage"],
        values["runtime"],
        values["excerpt"],
        "2026-12-09",
    )


def impacts(*records: Record, since: str = "") -> list[tuple[str, str]]:
    return [(f.impact, f.code) for f in classify(records, SURFACE, since=since)]


def test_stage_change_of_a_used_table() -> None:
    entry = record("a", "Attributed cost system table is in Beta", stage="beta")
    assert impacts(entry) == [("stage-change", "PK003")]
    assert classify([entry], SURFACE)[0].severity == "medium"


def test_same_stage_is_only_a_mention() -> None:
    entry = record("a", "Attributed cost system table is now generally available", stage="ga")
    assert impacts(entry) == [("mention", "PK006")]


def test_deprecation_is_high() -> None:
    entry = record("a", "Query changes", excerpt="system.billing.attributed_cost will be removed in March")
    found = classify([entry], SURFACE)
    assert [(f.impact, f.severity) for f in found] == [("deprecation", "high")]
    assert found[0].item.used_by == ("bricksmith.dab.genie_cost",)


def test_end_of_support_of_the_declared_runtime() -> None:
    entry = record("a", "Databricks Runtime 15.4 end of support", categories=("Databricks Runtime",), runtime="15.4")
    assert impacts(entry) == [("deprecation", "PK001")]


def test_behavior_change_is_high() -> None:
    entry = record("a", "Attributed cost system table no longer returns tags")
    assert impacts(entry) == [("behavior-change", "PK002")]


def test_coming_entry_naming_a_term() -> None:
    entry = record("a", "Attributed cost system table", stage="coming", categories=("whatscoming",))
    assert impacts(entry) == [("coming", "PK004")]


def test_newer_runtime_is_low_and_older_is_not_reported() -> None:
    newer = record("a", "Databricks Runtime 17.3 LTS is GA", categories=("Databricks Runtime",), runtime="17.3 LTS")
    older = record("b", "Databricks Runtime 13.3 LTS", categories=("Databricks Runtime",), runtime="13.3 LTS")
    assert impacts(newer, older) == [("runtime", "PK005")]
    assert newest_runtime([newer, older]) == "17.3 LTS"


def test_no_declared_runtime_means_no_runtime_finding() -> None:
    entry = record("a", "Databricks Runtime 17.3 LTS", categories=("Databricks Runtime",), runtime="17.3 LTS")
    assert classify([entry], (COST,)) == []


def test_matching_is_whole_phrase_and_case_insensitive() -> None:
    assert impacts(record("a", "ATTRIBUTED COST SYSTEM TABLE news")) == [("mention", "PK006")]
    assert impacts(record("a", "system.billing.attributed_costs are new")) == []
    assert impacts(record("a", "Unrelated feature")) == []


def test_since_drops_older_records() -> None:
    old = record("a", "Attributed cost system table", published="2026-01-02")
    assert impacts(old, since="2026-02-01") == []
    assert impacts(old, since="2026-01-01") == [("mention", "PK006")]


def test_report_splits_triaged_and_blocks_on_open_high() -> None:
    high = record("a", "system.billing.attributed_cost will be removed")
    low = record("b", "Attributed cost system table tip", published="2026-12-07")
    report = build_report([high, low], SURFACE, {})
    assert [f.record.id for f in report.blocking] == ["a"]
    done = {("a", COST.id): TriageEntry("a", COST.id, "ack", "seen", "2026-12-09")}
    report = build_report([high, low], SURFACE, done)
    assert report.blocking == ()
    assert [f.record.id for f in report.open] == ["b"]
    assert [(f.record.id, e.note) for f, e in report.triaged] == [("a", "seen")]
    assert report.to_dict()["blocking"] == 0

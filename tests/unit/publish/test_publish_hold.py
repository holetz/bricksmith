"""The hold of a publication group the gate stopped: evaluation, transitions, matching and the notice."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import AuthorizationError, PlanError
from bricksmith.publish.hold import (
    DISCARDED,
    HELD,
    PUBLISHED,
    RELEASED,
    FileNotifier,
    HoldRecord,
    check_matches,
    discard,
    evaluate_hold,
    mark_published,
    notice_for,
    release,
    require_released,
)
from bricksmith.publish.plan import Destination, PublishPlan
from bricksmith.quality.publication_gate import GateReport, Item, TableVerdict

if TYPE_CHECKING:
    from pathlib import Path

AT = "2026-12-06T10:00:00Z"
ORDERS, ZONES, STORES = "main.web.orders", "main.web.zones", "main.web.stores"


def destination(consumed: str) -> Destination:
    name = consumed.rsplit(".", 1)[1]
    return Destination(consumed, f"main.web_wip.{name}", name, name)


def plan(*tables: str, group: str = "daily") -> PublishPlan:
    return PublishPlan("f" * 64, group, tuple(destination(t) for t in tables))


def verdict(table: str, status: str, reason: str = "") -> TableVerdict:
    item = Item("check", "nullability id", status, reason)
    return TableVerdict(table, f"main.web_wip.{table.rsplit('.', 1)[1]}", "g", (item,))


def gate(*verdicts: TableVerdict, allow_unverified: bool = False) -> GateReport:
    return GateReport("sales", verdicts, {}, allow_unverified)


def held_record() -> HoldRecord:
    report = gate(verdict(ORDERS, "passed"), verdict(ZONES, "failed", "3 nulls"))
    record = evaluate_hold(plan(ORDERS, ZONES), report, at=AT)
    assert record is not None
    return record


def test_a_group_whose_tables_passed_is_not_held() -> None:
    report = gate(verdict(ORDERS, "passed"), verdict(ZONES, "passed"))

    assert evaluate_hold(plan(ORDERS, ZONES), report, at=AT) is None


def test_a_failing_member_holds_the_group_and_names_what_and_why() -> None:
    record = held_record()

    assert record.state == HELD
    assert [h.table for h in record.held] == [ZONES]
    assert record.held[0].status == "failed"
    assert record.held[0].reasons == ("check nullability id: failed (3 nulls)",)
    assert [d.consumed for d in record.destinations] == [ORDERS, ZONES]
    assert (record.plan_fingerprint, record.group, record.held_at) == ("f" * 64, "daily", AT)


def test_a_failing_table_outside_the_group_does_not_hold_it() -> None:
    report = gate(verdict(ORDERS, "passed"), verdict(STORES, "failed", "bad"))

    assert evaluate_hold(plan(ORDERS), report, at=AT) is None


def test_a_not_verified_member_holds_unless_unverified_is_allowed() -> None:
    unverified = verdict(ORDERS, "not_verified", "staged table could not be read")

    assert evaluate_hold(plan(ORDERS), gate(unverified), at=AT) is not None
    assert evaluate_hold(plan(ORDERS), gate(unverified, allow_unverified=True), at=AT) is None


def test_a_failure_holds_even_when_unverified_is_allowed() -> None:
    report = gate(verdict(ORDERS, "failed", "x"), allow_unverified=True)

    assert evaluate_hold(plan(ORDERS), report, at=AT) is not None


def test_a_member_without_a_verdict_counts_as_not_verified() -> None:
    record = evaluate_hold(plan(ORDERS, ZONES), gate(verdict(ORDERS, "passed")), at=AT)

    assert record is not None
    assert [(h.table, h.status) for h in record.held] == [(ZONES, "not_verified")]
    assert "no verdict" in record.held[0].reasons[0]


def test_the_record_round_trips_through_json() -> None:
    record = release(held_record(), by="Ana Souza", reason="late feed, checked by hand", at=AT)

    assert HoldRecord.from_json(record.to_json()) == record


def test_an_unknown_version_or_state_is_refused() -> None:
    data = held_record().to_dict()

    with pytest.raises(PlanError, match="version"):
        HoldRecord.from_dict({**data, "version": 9})
    with pytest.raises(PlanError, match="state"):
        HoldRecord.from_dict({**data, "state": "approved"})


def test_release_records_who_why_and_when() -> None:
    record = release(held_record(), by="  Ana Souza ", reason=" checked ", at="2026-12-06T11:00:00Z")

    assert record.state == RELEASED
    assert record.released is not None
    assert (record.released.by, record.released.reason, record.released.at) == (
        "Ana Souza",
        "checked",
        "2026-12-06T11:00:00Z",
    )


@pytest.mark.parametrize(("by", "reason"), [("", "why"), ("   ", "why"), ("Ana", ""), ("Ana", "  ")])
def test_release_needs_a_named_person_and_a_reason(by: str, reason: str) -> None:
    with pytest.raises(PlanError, match="needs"):
        release(held_record(), by=by, reason=reason, at=AT)


def test_only_a_held_group_can_be_released() -> None:
    released = release(held_record(), by="Ana", reason="ok", at=AT)

    with pytest.raises(PlanError, match="released"):
        release(released, by="Ana", reason="again", at=AT)
    with pytest.raises(PlanError, match="discarded"):
        release(discard(held_record(), by="Ana", reason="bad", at=AT), by="Ana", reason="ok", at=AT)


def test_discard_works_from_held_or_released_and_not_from_published() -> None:
    assert discard(held_record(), by="Ana", reason="bad data", at=AT).state == DISCARDED
    released = release(held_record(), by="Ana", reason="ok", at=AT)
    assert discard(released, by="Ana", reason="changed my mind", at=AT).state == DISCARDED
    published = mark_published(released)
    with pytest.raises(PlanError, match="published"):
        discard(published, by="Ana", reason="late", at=AT)


def test_discard_needs_a_named_person_and_a_reason() -> None:
    with pytest.raises(PlanError, match="needs"):
        discard(held_record(), by="", reason="bad", at=AT)
    with pytest.raises(PlanError, match="needs"):
        discard(held_record(), by="Ana", reason=" ", at=AT)


def test_only_a_released_group_can_be_marked_published() -> None:
    assert mark_published(release(held_record(), by="Ana", reason="ok", at=AT)).state == PUBLISHED
    with pytest.raises(PlanError, match="held"):
        mark_published(held_record())


def test_publication_needs_the_matching_hold_released() -> None:
    report = gate(verdict(ORDERS, "passed"), verdict(ZONES, "failed", "3 nulls"))
    target = plan(ORDERS, ZONES)
    held = held_record()
    released = release(held, by="Ana", reason="ok", at=AT)

    require_released(released, target, report)
    with pytest.raises(AuthorizationError, match="released"):
        require_released(held, target, report)


def test_a_hold_of_another_plan_group_or_gate_report_does_not_match() -> None:
    report = gate(verdict(ORDERS, "passed"), verdict(ZONES, "failed", "3 nulls"))
    released = release(held_record(), by="Ana", reason="ok", at=AT)
    other_report = gate(verdict(ORDERS, "passed"), verdict(ZONES, "failed", "4 nulls"))
    other_plan = PublishPlan("a" * 64, "daily", plan(ORDERS, ZONES).destinations)

    check_matches(released, plan(ORDERS, ZONES), report)
    with pytest.raises(PlanError, match="another"):
        check_matches(released, plan(ORDERS, ZONES), other_report)
    with pytest.raises(PlanError, match="another"):
        check_matches(released, other_plan, report)
    with pytest.raises(PlanError, match="another"):
        check_matches(released, plan(ORDERS, ZONES, group="all"), report)


def test_the_notice_says_what_was_held_why_and_how_to_go_on() -> None:
    text = notice_for(held_record(), "hold.json").text

    assert "HELD: group daily" in text
    assert f"{ZONES}: failed" in text
    assert "check nullability id: failed (3 nulls)" in text
    assert "bricksmith publish release --hold hold.json --by NAME --reason TEXT" in text
    assert "bricksmith publish discard --hold hold.json" in text
    assert ORDERS not in text


def test_the_notice_of_a_release_names_the_person() -> None:
    text = notice_for(release(held_record(), by="Ana Souza", reason="checked", at=AT)).text

    assert text.startswith("RELEASED: group daily")
    assert "Ana Souza: checked" in text


def test_the_file_notifier_appends_one_json_line_per_notice(tmp_path: Path) -> None:
    notifier = FileNotifier(tmp_path / "notices.jsonl")
    held = held_record()

    notifier.send(notice_for(held))
    notifier.send(notice_for(release(held, by="Ana", reason="ok", at=AT)))

    lines = [json.loads(line) for line in (tmp_path / "notices.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [line["kind"] for line in lines] == ["held", "released"]
    assert lines[0]["hold"]["held"][0]["table"] == ZONES
    assert lines[1]["hold"]["released"]["by"] == "Ana"

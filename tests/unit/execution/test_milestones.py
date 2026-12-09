"""The milestone ledger: declarations stand, an undo appends and cancels, nothing is rewritten, the gate lists gaps."""

from __future__ import annotations

import dataclasses

import pytest

from bricksmith.errors import ValidationError
from bricksmith.runner.milestones import (
    DECLARE,
    UNDO,
    MemoryMilestoneLedger,
    MilestoneEntry,
    MilestoneError,
    MilestoneGate,
    MilestonesMissingError,
    declare,
    standing,
    undo,
)

PERIOD = "2026-11"


def declared(ledger: MemoryMilestoneLedger, milestone: str, at: float = 1.0) -> MilestoneEntry:
    return declare(ledger, PERIOD, milestone, author="ana", evidence="inputs checked", apply=True, now=at).entry


def test_a_declared_milestone_stands_with_its_author_time_and_evidence() -> None:
    ledger = MemoryMilestoneLedger()

    entry = declared(ledger, "inputs-ready", at=10.0)

    assert ledger.entries(PERIOD) == [entry]
    assert (entry.action, entry.author, entry.at, entry.evidence) == (DECLARE, "ana", 10.0, "inputs checked")
    assert standing(ledger.entries(PERIOD)) == {"inputs-ready": entry}


def test_declare_previews_without_apply() -> None:
    ledger = MemoryMilestoneLedger()

    write = declare(ledger, PERIOD, "inputs-ready", author="ana", evidence="e")

    assert write.applied is False
    assert ledger.entries(PERIOD) == []
    assert write.lines()[-1].startswith("preview only")


def test_undo_appends_a_row_and_the_milestone_stops_counting() -> None:
    ledger = MemoryMilestoneLedger()
    first = declared(ledger, "inputs-ready")

    write = undo(ledger, PERIOD, "inputs-ready", author="bia", reason="wrong file", apply=True, now=2.0)

    entries = ledger.entries(PERIOD)
    assert entries == [first, write.entry]
    assert (write.entry.action, write.entry.undoes, write.entry.evidence) == (UNDO, first.entry_id, "wrong file")
    assert standing(entries) == {}
    assert MilestoneGate(ledger, PERIOD, ("inputs-ready",)).missing() == ["inputs-ready"]


def test_a_milestone_may_be_declared_again_after_an_undo() -> None:
    ledger = MemoryMilestoneLedger()
    declared(ledger, "inputs-ready")
    undo(ledger, PERIOD, "inputs-ready", author="bia", reason="wrong", apply=True, now=2.0)

    again = declared(ledger, "inputs-ready", at=3.0)

    assert standing(ledger.entries(PERIOD)) == {"inputs-ready": again}
    assert len(ledger.entries(PERIOD)) == 3


def test_an_undo_cancels_its_target_even_when_it_is_timestamped_earlier() -> None:
    ledger = MemoryMilestoneLedger()
    first = declared(ledger, "inputs-ready", at=5.0)

    undo(ledger, PERIOD, "inputs-ready", author="bia", reason="skewed clock", apply=True, now=4.0)

    assert first.entry_id in {e.undoes for e in ledger.entries(PERIOD)}
    assert standing(ledger.entries(PERIOD)) == {}


def test_a_milestone_declared_again_with_an_earlier_clock_than_the_undone_one_stands() -> None:
    ledger = MemoryMilestoneLedger()
    declared(ledger, "inputs-ready", at=100.0)
    undo(ledger, PERIOD, "inputs-ready", author="bia", reason="wrong", apply=True, now=110.0)

    again = declared(ledger, "inputs-ready", at=90.0)

    assert standing(ledger.entries(PERIOD)) == {"inputs-ready": again}
    MilestoneGate(ledger, PERIOD, ("inputs-ready",)).require()


def test_a_redeclaration_between_the_undone_declaration_and_its_undo_stands() -> None:
    ledger = MemoryMilestoneLedger()
    declared(ledger, "inputs-ready", at=100.0)
    undo(ledger, PERIOD, "inputs-ready", author="bia", reason="wrong", apply=True, now=110.0)

    again = declared(ledger, "inputs-ready", at=105.0)

    assert standing(ledger.entries(PERIOD)) == {"inputs-ready": again}


def test_two_uncancelled_declarations_of_one_milestone_leave_the_later_standing() -> None:
    first = MilestoneEntry(PERIOD, "inputs-ready", DECLARE, "ana", 1.0, "e", "a")
    second = MilestoneEntry(PERIOD, "inputs-ready", DECLARE, "bia", 2.0, "e", "b")

    assert standing([second, first]) == {"inputs-ready": second}


def test_undoing_the_latest_of_two_uncancelled_declarations_closes_the_gate() -> None:
    first = MilestoneEntry(PERIOD, "inputs-ready", DECLARE, "ana", 1.0, "e", "a")
    second = MilestoneEntry(PERIOD, "inputs-ready", DECLARE, "bia", 2.0, "e", "b")
    ledger = MemoryMilestoneLedger()
    ledger.append(first)
    ledger.append(second)

    undo(ledger, PERIOD, "inputs-ready", author="cy", reason="wrong", apply=True, now=3.0)

    assert standing(ledger.entries(PERIOD)) == {}
    with pytest.raises(MilestonesMissingError):
        MilestoneGate(ledger, PERIOD, ("inputs-ready",)).require()


def test_a_declaration_never_sorts_before_the_entries_it_follows() -> None:
    ledger = MemoryMilestoneLedger()
    declared(ledger, "inputs-ready", at=100.0)
    undo(ledger, PERIOD, "inputs-ready", author="bia", reason="wrong", apply=True, now=110.0)

    again = declared(ledger, "inputs-ready", at=90.0)

    assert again.at > 110.0


def test_declaring_a_standing_milestone_and_undoing_an_absent_one_are_refused() -> None:
    ledger = MemoryMilestoneLedger()
    declared(ledger, "inputs-ready")

    with pytest.raises(MilestoneError, match="already stands"):
        declare(ledger, PERIOD, "inputs-ready", author="bia", evidence="e", apply=True)
    with pytest.raises(MilestoneError, match="nothing to undo"):
        undo(ledger, PERIOD, "published", author="bia", reason="r", apply=True)
    assert len(ledger.entries(PERIOD)) == 1


def test_the_ledger_rejects_updates_and_deletes() -> None:
    ledger = MemoryMilestoneLedger()
    entry = declared(ledger, "inputs-ready")

    assert not [name for name in dir(ledger) if name.startswith(("update", "delete", "remove", "set", "clear"))]
    with pytest.raises(dataclasses.FrozenInstanceError):
        entry.author = "mallory"  # type: ignore[misc]
    ledger.entries(PERIOD).clear()
    with pytest.raises(MilestoneError, match="never rewritten"):
        ledger.append(dataclasses.replace(entry, author="mallory"))
    assert ledger.entries(PERIOD) == [entry]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"action": "delete"}, "action"),
        ({"author": " "}, "author"),
        ({"evidence": ""}, "evidence"),
        ({"undoes": "x"}, "only an undo"),
        ({"action": UNDO}, "only an undo"),
    ],
)
def test_an_entry_refuses_bad_fields(changes: dict[str, str], message: str) -> None:
    base = {
        "period": PERIOD,
        "milestone": "m",
        "action": DECLARE,
        "author": "ana",
        "at": 1.0,
        "evidence": "e",
        "entry_id": "id-1",
    }
    with pytest.raises(MilestoneError, match=message):
        MilestoneEntry(**{**base, **changes})  # type: ignore[arg-type]


def test_an_entry_round_trips_through_its_dict() -> None:
    entry = MilestoneEntry(PERIOD, "m", UNDO, "ana", 1.5, "why", "id-2", undoes="id-1")

    assert MilestoneEntry.from_dict(entry.to_dict()) == entry


def test_the_gate_lists_every_missing_milestone_in_declared_order() -> None:
    ledger = MemoryMilestoneLedger()
    declared(ledger, "inputs-ready")
    gate = MilestoneGate(ledger, PERIOD, ("reviewed", "inputs-ready", "published"))

    with pytest.raises(MilestonesMissingError) as raised:
        gate.require()

    assert raised.value.missing == ("reviewed", "published")
    assert isinstance(raised.value, ValidationError)
    assert "reviewed, published" in str(raised.value)


def test_the_gate_passes_when_every_milestone_stands_and_ignores_other_periods() -> None:
    ledger = MemoryMilestoneLedger()
    declared(ledger, "inputs-ready")
    declare(ledger, "2026-10", "reviewed", author="ana", evidence="e", apply=True)

    MilestoneGate(ledger, PERIOD, ("inputs-ready",)).require()
    assert MilestoneGate(ledger, PERIOD, ("reviewed",)).missing() == ["reviewed"]
    assert MilestoneGate(ledger, PERIOD, ()).missing() == []


def test_the_gate_refuses_a_blank_period_or_name() -> None:
    with pytest.raises(MilestoneError):
        MilestoneGate(MemoryMilestoneLedger(), " ", ("m",))
    with pytest.raises(MilestoneError):
        MilestoneGate(MemoryMilestoneLedger(), PERIOD, ("",))


def test_an_undo_with_an_implausible_time_never_bases_the_next_declaration() -> None:
    ledger = MemoryMilestoneLedger()
    declared(ledger, "inputs-ready", at=1_796_000_000.0)
    undo(ledger, PERIOD, "inputs-ready", author="bia", reason="wrong", apply=True, now=1e18)

    again = declared(ledger, "inputs-ready", at=1_796_100_000.0)

    assert again.at == 1_796_100_000.0
    assert standing(ledger.entries(PERIOD)) == {"inputs-ready": again}


def test_an_implausible_declaration_time_never_bases_the_next_one() -> None:
    ledger = MemoryMilestoneLedger()
    ledger.append(MilestoneEntry(PERIOD, "inputs-ready", DECLARE, "ana", float("nan"), "e", "a"))
    undo(ledger, PERIOD, "inputs-ready", author="bia", reason="wrong", apply=True, now=5.0)

    again = declared(ledger, "inputs-ready", at=10.0)

    assert again.at == 10.0
    assert standing(ledger.entries(PERIOD)) == {"inputs-ready": again}


def test_an_implausible_declaration_time_never_wins_by_clock() -> None:
    bad = MilestoneEntry(PERIOD, "inputs-ready", DECLARE, "ana", 1e18, "e", "a")
    good = MilestoneEntry(PERIOD, "inputs-ready", DECLARE, "bia", 5.0, "e", "b")

    assert standing([good, bad]) == {"inputs-ready": good}


def test_a_ledger_written_before_the_clamp_reads_as_it_did_in_485() -> None:
    first = MilestoneEntry(PERIOD, "inputs-ready", DECLARE, "ana", 100.0, "e", "d1")
    cancel = MilestoneEntry(PERIOD, "inputs-ready", UNDO, "bia", 110.0, "wrong", "u1", undoes="d1")
    again = MilestoneEntry(PERIOD, "inputs-ready", DECLARE, "ana", 90.0, "e", "d2")

    assert standing([first, cancel, again]) == {"inputs-ready": again}


def test_closing_for_an_unorderable_ledger_says_why() -> None:
    d2 = MilestoneEntry(PERIOD, "inputs-ready", DECLARE, "ana", 90.0, "e", "d2")
    d1 = MilestoneEntry(PERIOD, "inputs-ready", DECLARE, "ana", 100.0, "e", "d1")
    cancel = MilestoneEntry(PERIOD, "inputs-ready", UNDO, "bia", 110.0, "wrong", "u1", undoes="d1")
    ledger = MemoryMilestoneLedger()
    for entry in (d2, d1, cancel):
        ledger.append(entry)

    with pytest.raises(MilestonesMissingError, match="cannot be told apart"):
        MilestoneGate(ledger, PERIOD, ("inputs-ready",)).require()


def test_an_entry_with_an_unrepresentable_time_still_prints() -> None:
    entry = MilestoneEntry(PERIOD, "inputs-ready", UNDO, "bia", 1e18, "wrong", "u1", undoes="d1")

    assert "unrepresentable time" in entry.line()

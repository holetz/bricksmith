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
    plausible,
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


def _d(entry_id: str, at: float) -> MilestoneEntry:
    return MilestoneEntry(PERIOD, "inputs-ready", DECLARE, "ana", at, "e", entry_id)


def _u(entry_id: str, at: float, of: str) -> MilestoneEntry:
    return MilestoneEntry(PERIOD, "inputs-ready", UNDO, "bia", at, "wrong", entry_id, undoes=of)


def test_undoing_the_last_recorded_declaration_closes_the_gate_whatever_the_clocks_say() -> None:
    # 504: the three ledgers of the Problem, in append order.
    ledgers = {
        "later-clock-first": [_d("d1", 100.0), _d("d2", 1e18), _u("u2", 110.0, "d2")],
        "older-declarations-between": [
            _d("d1", 100.0),
            _u("u1", 110.0, "d1"),
            _d("d2", 95.0),
            _d("d3", 90.0),
            _u("u3", 120.0, "d3"),
        ],
        "clock-skew": [_d("d1", 300.0), _d("d2", 200.0), _u("u2", 210.0, "d2")],
    }
    for name, ledger in ledgers.items():
        assert standing(ledger) == {}, name


def test_closing_for_the_last_recorded_undo_says_why() -> None:
    ledger = MemoryMilestoneLedger()
    for entry in (_d("d1", 300.0), _d("d2", 200.0), _u("u2", 210.0, "d2")):
        ledger.append(entry)

    with pytest.raises(MilestonesMissingError, match="d2"):
        MilestoneGate(ledger, PERIOD, ("inputs-ready",)).require()


def test_an_older_declaration_does_not_come_back_when_the_newer_one_is_undone() -> None:
    ledger = [_d("d1", 100.0), _d("d2", 200.0), _u("u2", 210.0, "d2")]

    assert standing(ledger) == {}
    assert standing([*ledger, _d("d3", 50.0)]) == {"inputs-ready": _d("d3", 50.0)}


class _UnorderedLedger:
    """A store that hands entries back by clock and promises no append order (the Delta read)."""

    def __init__(self, *entries: MilestoneEntry) -> None:
        self._entries = list(entries)

    def ensure(self) -> None:
        pass

    def append(self, entry: MilestoneEntry) -> None:
        self._entries.append(entry)

    def entries(self, period: str) -> list[MilestoneEntry]:
        return sorted((e for e in self._entries if e.period == period), key=lambda e: (e.at, e.entry_id))


def test_a_store_without_append_order_closes_a_milestone_with_an_undone_declaration_and_says_so() -> None:
    ledger = _UnorderedLedger(_d("d1", 100.0), _d("d2", 200.0), _u("u2", 210.0, "d2"))
    gate = MilestoneGate(ledger, PERIOD, ("inputs-ready",))

    with pytest.raises(MilestonesMissingError, match="append order"):
        gate.require()


def test_a_store_without_append_order_still_passes_a_milestone_never_undone() -> None:
    ledger = _UnorderedLedger(_d("d1", 100.0), _d("d2", 200.0))

    MilestoneGate(ledger, PERIOD, ("inputs-ready",)).require()


def _pre_500_standing(entries: list[MilestoneEntry]) -> dict[str, MilestoneEntry]:
    """The fold of dfe3efd5 (before #500): clock order, a cancelled later declaration removes the standing one."""
    found = sorted(entries, key=lambda e: (e.at, e.entry_id))
    cancelled = {e.undoes for e in found if e.action == UNDO}
    current: dict[str, MilestoneEntry] = {}
    for entry in found:
        if entry.action != DECLARE:
            continue
        if entry.entry_id in cancelled:
            current.pop(entry.milestone, None)
        else:
            current[entry.milestone] = entry
    return current


def _small_ledgers() -> list[list[MilestoneEntry]]:
    # What declare() can write: plausible clocks, each declaration stamped after every earlier one (#492, #500).
    clocks = (90.0, 100.0, 200.0, 300.0)
    ledgers: list[list[MilestoneEntry]] = []

    def grow(ledger: list[MilestoneEntry]) -> None:
        ledgers.append(ledger)
        if len(ledger) >= 5:
            return
        n = len(ledger)
        seen = max((e.at for e in ledger if e.action == DECLARE), default=0.0)
        for at in (c for c in clocks if c > seen):
            grow([*ledger, _d(f"d{n}", at)])
        for target in [e.entry_id for e in ledger if e.action == DECLARE]:
            for at in (95.0, 110.0, 210.0):
                grow([*ledger, _u(f"u{n}", at, target)])

    grow([])
    return ledgers


def test_nothing_closed_before_500_is_open_now_over_every_small_ledger() -> None:
    ledgers = _small_ledgers()
    assert len(ledgers) > 1000
    for ledger in ledgers:
        opened_now = set(standing(ledger)) - set(_pre_500_standing(ledger))
        assert not opened_now, ledger


def test_a_declaration_standing_now_is_the_one_that_stood_before_500_or_none() -> None:
    for ledger in _small_ledgers():
        now, before = standing(ledger), _pre_500_standing(ledger)
        assert all(before.get(m) == e for m, e in now.items()) or not now, ledger


def _clock_ledgers() -> list[list[MilestoneEntry]]:
    # Every ledger of up to four entries over the clocks {1, 2, 3, 1e18}, in append order (#512).
    clocks = (1.0, 2.0, 3.0, 1e18)
    ledgers: list[list[MilestoneEntry]] = []

    def grow(ledger: list[MilestoneEntry]) -> None:
        ledgers.append(ledger)
        if len(ledger) >= 4:
            return
        n = len(ledger)
        for at in clocks:
            grow([*ledger, _d(f"d{n}", at)])
        for target in [e.entry_id for e in ledger if e.action == DECLARE]:
            for at in clocks:
                grow([*ledger, _u(f"u{n}", at, target)])

    grow([])
    return ledgers


def _as_delta_rows(ledger: list[MilestoneEntry]) -> list[MilestoneEntry]:
    return sorted(ledger, key=lambda e: (e.at, e.entry_id))


def _written_ledgers(monkeypatch: pytest.MonkeyPatch) -> list[list[MilestoneEntry]]:
    """Every ledger that up to four calls of declare() and undo() can write, clocks drawn from {1, 2, 3, 1e18}."""
    import itertools  # noqa: PLC0415

    from bricksmith.runner import milestones as module  # noqa: PLC0415

    counter = itertools.count()

    class _Id:
        @property
        def hex(self) -> str:
            return f"e{next(counter):06d}"

    monkeypatch.setattr(module.uuid, "uuid4", _Id)
    found: list[list[MilestoneEntry]] = []

    def grow(entries: list[MilestoneEntry]) -> None:
        found.append(entries)
        if len(entries) >= 4:
            return
        for action in (declare, undo):
            for now in (1.0, 2.0, 3.0, 1e18):
                ledger = MemoryMilestoneLedger()
                for entry in entries:
                    ledger.append(entry)
                extra = {"evidence": "e"} if action is declare else {"reason": "wrong"}
                try:
                    write = action(ledger, PERIOD, "inputs-ready", author="ana", apply=True, now=now, **extra)  # type: ignore[operator]
                except MilestoneError:
                    continue
                grow([*entries, write.entry])

    grow([])
    return found


def _redeclared_after_cancelling_an_implausible_clock(ledger: list[MilestoneEntry]) -> bool:
    """Whether a declaration was recorded after the undo of one stamped with an implausible time (#485's case).

    dfe3efd5 ranks such a time as the latest and so closes the milestone for good; #485 decided that a declaration made
    after that undo stands, and its tests keep that, so the pin below leaves this one shape out.
    """
    bad = {e.entry_id for e in ledger if e.action == DECLARE and not plausible(e.at)}
    undone_at = [i for i, e in enumerate(ledger) if e.action == UNDO and e.undoes in bad]
    return any(e.action == DECLARE for i, e in enumerate(ledger) if undone_at and i > undone_at[0])


def test_nothing_closed_on_dfe3efd5_is_open_now_over_every_ledger_declare_and_undo_can_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ledgers = _written_ledgers(monkeypatch)
    assert len(ledgers) > 100
    assert any(not plausible(e.at) for ledger in ledgers for e in ledger)
    for ledger in (ledger for ledger in ledgers if not _redeclared_after_cancelling_an_implausible_clock(ledger)):
        before = set(_pre_500_standing(ledger))
        assert not set(standing(ledger)) - before, ("append order", ledger)
        rows = _as_delta_rows(ledger)
        assert not set(standing(rows, append_ordered=False)) - set(_pre_500_standing(rows)), ("clock order", ledger)


def test_an_implausible_clock_never_opens_what_a_plausible_one_would_close() -> None:
    ledger = [_d("d1", 1e18), _d("d2", 100.0), _u("u1", 110.0, "d1")]

    assert standing(ledger) == {}
    gate = MilestoneGate(_UnorderedLedger(*ledger), PERIOD, ("inputs-ready",))
    assert gate.missing() == ["inputs-ready"]


def test_the_gate_and_the_status_fold_agree_over_every_ledger_whatever_the_store_order() -> None:
    from bricksmith.runner.milestones import read_standing  # noqa: PLC0415

    for ledger in _clock_ledgers():
        for store in (_UnorderedLedger(*ledger), _OrderedLedger(*ledger)):
            state = read_standing(store, PERIOD)
            gate = MilestoneGate(store, PERIOD, ("inputs-ready",))
            assert (gate.missing() == []) == ("inputs-ready" in state.found), ledger
            assert gate.reasons() == ([state.closed["inputs-ready"]] if "inputs-ready" in state.closed else []), ledger


class _OrderedLedger(_UnorderedLedger):
    append_ordered = True

    def entries(self, period: str) -> list[MilestoneEntry]:
        return [e for e in self._entries if e.period == period]

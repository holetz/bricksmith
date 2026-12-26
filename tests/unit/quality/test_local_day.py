"""Deadlines, ages and written instants are judged in the local day, one zone behind UTC and one ahead."""

from __future__ import annotations

import datetime as dt
import json
import os
from typing import TYPE_CHECKING

import pytest

from bricksmith.quality import dimensions as dims
from bricksmith.quality import measures as m
from bricksmith.runner.milestones import MilestoneEntry
from tests.fixtures.portal_clock import AHEAD, BEHIND, clock_at

if TYPE_CHECKING:
    from pathlib import Path

ZONES = pytest.mark.parametrize(("zone", "now"), [BEHIND, AHEAD], ids=["behind", "ahead"])


def local(now: str) -> dt.date:
    return dt.date.fromisoformat(now[:10])


def utc(now: str) -> str:
    """Return ``now`` written in UTC: its date is not the local one."""
    return dt.datetime.fromisoformat(now).astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def declared(today: dt.date, **more: object) -> dims.Declaration:
    return dims.parse(
        {
            "dimensions": ["a"],
            "evidence": [{"dimension": "a", "kind": "check", "ref": "r", "dataset": "s", "max_age_days": 0}],
            "deadlines": {"s": today.isoformat()},
            "ledger": "ledger.json",
            **more,
        }
    )


@ZONES
def test_a_deadline_of_today_is_not_passed_and_a_pass_of_today_is_not_stale(
    tmp_path: Path, zone: str, now: str
) -> None:
    today = local(now)
    with clock_at(tmp_path, zone, now):
        missing = dims.evaluate(declared(today), lambda _item: None)[0].evidence[0]
        passed = dims.evaluate(declared(today), lambda _item: dims.Observation("pass", today))[0].evidence[0]
        pending = m.deliveries([m.Delivery("p", "published", today)], [])[0]
    assert (missing.state, missing.overdue) == (dims.MISSING, False)
    assert passed.state == dims.PROVEN
    assert (pending.state, pending.delay_days) == (m.PENDING, 0)


@ZONES
def test_an_instant_of_a_ledger_row_is_its_local_day_and_one_without_offset_keeps_its_date(
    tmp_path: Path, zone: str, now: str
) -> None:
    today = local(now)
    with clock_at(tmp_path, zone, now):
        for at in (utc(now), f"{today}T23:59:59", today.isoformat()):
            (tmp_path / "ledger.json").write_text(json.dumps([{"ref": "r", "status": "pass", "at": at}]))
            decl = declared(today)
            found = dims.evaluate(decl, dims.ledger_probe(decl, tmp_path))[0].evidence[0]
            assert (at, found.state, found.observed) == (at, dims.PROVEN, today)


@ZONES
def test_delivery_revision_and_document_days_are_local(tmp_path: Path, zone: str, now: str) -> None:
    today = local(now)
    stamp = dt.datetime.fromisoformat(now).timestamp()
    (tmp_path / "sla.md").write_text("sla")
    os.utime(tmp_path / "sla.md", (stamp, stamp))
    decl = dims.parse({"dimensions": ["a"], "evidence": [{"dimension": "a", "kind": "document", "ref": "sla.md"}]})
    with clock_at(tmp_path, zone, now):
        entry = MilestoneEntry.from_dict(
            {
                "period": "p",
                "milestone": "published",
                "author": "ana",
                "at": stamp,
                "action": "declare",
                "evidence": "e",
                "entry_id": "1",
            }
        )
        done = m.deliveries([m.Delivery("p", "published", today)], [entry])[0]
        row = m.record_revision(tmp_path / "rev.json", "t", "p", 1)
        report = m.revisions([{"table": "t", "period": "p", "value": 1, "at": utc(now)}])
        document = dims.evaluate(decl, dims.ledger_probe(decl, tmp_path))[0].evidence[0]
    assert (done.state, done.delivered, done.delay_days) == (m.ON_TIME, today, 0)
    assert row["at"] == today.isoformat()
    assert report.tables[0].periods[0].first.at == today
    assert document.observed == today


def test_an_instant_no_day_here_holds_is_not_a_date() -> None:
    assert m.revisions([{"table": "t", "period": "p", "value": 1, "at": "0001-01-01T00:00:00+14:00"}]).unreadable == 1

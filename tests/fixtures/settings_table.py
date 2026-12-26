"""A settings table in memory whose reads run the real statements, and rows that decide the same thing in many ways.

:class:`SettingsTable` is the SQL runner behind :class:`bricksmith.monitor.settings_ops.SettingsOperations` in the
offline tests: SQLite runs every ``SELECT`` as it was written, over the rows held at that moment. An ``INSERT`` is taken
from its parameters, because SQLite has no ``DATE`` type to cast to. :func:`assert_same_answers` compares each read with
the fold of the monitors over the same rows; the unit tests call it over SQLite and the local Spark ones over Delta.
"""

from __future__ import annotations

import random
import re
import sqlite3
from typing import TYPE_CHECKING, Any

from bricksmith.monitor.settings import (
    APPLIED,
    APPROVED,
    PROPOSED,
    REJECTED,
    RELAX,
    SETTINGS_COLUMNS,
    effective,
    latest,
    pending,
    setting_row,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.monitor.settings_ops import SettingsOperations

DAYS = ("2026-01-01", "2026-01-05", "2026-01-20", "2026-03-01")  # the dates the answers are compared on
WHO = (("stability", "orders"), ("stability", "stock"), ("model", "orders"), ("model", "churn"))


class SettingsTable:
    """Run the statements of one settings table over ``rows``, which a test may change at any time."""

    def __init__(self, rows: Sequence[Mapping[str, Any]] = ()) -> None:
        """Hold the rows; ``calls`` keeps every statement with its parameters."""
        self.rows: list[dict[str, Any]] = [dict(r) for r in rows]
        self.calls: list[tuple[str, dict[str, object]]] = []

    def run(self, statement: str, params: Mapping[str, object] | None = None) -> list[dict[str, Any]]:
        """Run one statement of the settings operations."""
        values = dict(params or {})
        self.calls.append((statement, values))
        if statement.startswith("CREATE"):
            return []
        if statement.startswith("INSERT"):
            self.rows.append(values)
            return []
        base = sqlite3.connect(":memory:")
        try:
            base.row_factory = sqlite3.Row
            base.execute(f"CREATE TABLE settings ({', '.join(f'`{c}` TEXT' for c in SETTINGS_COLUMNS)})")
            marks = ", ".join("?" for _ in SETTINGS_COLUMNS)
            held = [tuple(r.get(c) for c in SETTINGS_COLUMNS) for r in self.rows]
            base.executemany(f"INSERT INTO settings VALUES ({marks})", held)  # noqa: S608 - fixed names
            text = re.sub(r"\bFROM \w+\.\w+\.\w+", "FROM settings", statement)  # SQLite has no catalog.schema.table
            return [dict(r) for r in base.execute(text, values)]
        finally:
            base.close()


def change(who: tuple[str, str], key: str, state: str, at: str, **options: Any) -> dict[str, Any]:  # noqa: ANN401
    """Return one row of a rule of ``who``: ``at`` its instant; ``start``, ``of``, ``red`` and ``body`` optional."""
    red = options.get("red", 0.5)
    body = {"id": key, "metric": "psi", "limits": {"green": 0.1, "red": red}}
    return setting_row(
        monitor=who[0], entity=who[1], kind="rule", key=key, body=options.get("body", body),
        effective_from=options.get("start", at), state=state, direction=RELAX, refers_to=options.get("of", ""),
        author="ana", reason="r", created_at=f"{at}T10:00:00+00:00",
    )  # fmt: skip


def told_rows() -> list[dict[str, Any]]:
    """Return the rows by hand: each decision, a replaced proposal, rows out of order, equal instants, a removal."""
    orders, stock, model = WHO[0], WHO[1], WHO[2]
    first = change(orders, "a", PROPOSED, "2026-01-01")
    raised = change(orders, "a", PROPOSED, "2026-01-04", red=0.7)
    refused = change(orders, "a", PROPOSED, "2026-01-06", red=0.9)
    replaced, waiting = (change(orders, "b", PROPOSED, f"2026-01-0{d}", red=d) for d in (2, 3))
    late = change(orders, "c", PROPOSED, "2026-01-09")  # its rejection carries an earlier instant
    tied = change(stock, "d", PROPOSED, "2026-01-07")  # its approval carries the same instant
    rows = [
        change(orders, "a", REJECTED, "2026-01-07", of=refused["change_id"], red=0.9),
        refused, raised, first, waiting, replaced, tied, late,
        change(orders, "a", APPROVED, "2026-01-02", of=first["change_id"]),
        change(orders, "a", APPROVED, "2026-01-05", of=raised["change_id"], red=0.7),
        change(orders, "c", REJECTED, "2026-01-08", of=late["change_id"]),
        change(stock, "d", APPROVED, "2026-01-07", of=tied["change_id"]),
        *(change(stock, "e", APPLIED, "2026-01-03", red=r) for r in (0.2, 0.3, 0.4)),  # one instant, three values
        change(stock, "f", APPLIED, "2026-01-02"), change(stock, "f", APPLIED, "2026-01-04", body=None),  # removed
        change(stock, "g", APPLIED, "2026-01-02", start="2026-01-10"),  # written first, takes effect last
        change(stock, "g", APPLIED, "2026-01-03", start="2026-01-04", red=0.6),
        change(model, "a", APPLIED, "2026-01-08", red=0.8),  # the same entity name and key on the other monitor
        change(model, "a", PROPOSED, "2026-01-09", red=0.8),
    ]  # fmt: skip
    policy = {**change(stock, "p", APPLIED, "2026-01-02"), "kind": "persistence", "body": '{"red": 1}'}
    rows += [{**policy, "key": "", "change_id": "p1"}, {**policy, "key": None, "change_id": "p2"}]  # one parameter
    return rows


def drawn_rows(seed: int, count: int = 150) -> list[dict[str, Any]]:
    """Return ``count`` rows drawn with ``seed``: few keys and few instants, so ties and replacements are common."""
    draw = random.Random(seed)  # noqa: S311 - test data, not a secret
    rows: list[dict[str, Any]] = []
    while len(rows) < count:
        who, key, at = draw.choice(WHO), draw.choice("abcd"), f"2026-01-{draw.randint(1, 9):02d}"
        start = f"2026-01-{draw.randint(1, 25):02d}"
        proposals = [r for r in rows if r["state"] == PROPOSED]
        if proposals and draw.random() < 0.4:
            of = draw.choice(proposals)
            who, state = (of["monitor"], of["entity"]), draw.choice((APPROVED, REJECTED))
            rows.append(change(who, of["key"], state, at, start=start, of=of["change_id"], red=draw.randint(1, 9)))
        else:
            state = draw.choice((PROPOSED, PROPOSED, APPLIED))
            rows.append(change(who, key, state, at, start=start, red=draw.randint(1, 9)))
    draw.shuffle(rows)
    return rows


def _in_order(rows: Any) -> list[dict[str, Any]]:  # noqa: ANN401 - rows of any kind of mapping
    return sorted((dict(r) for r in rows), key=lambda r: (r["created_at"], r["change_id"]))


def assert_same_answers(ops: SettingsOperations, rows: list[dict[str, Any]]) -> None:
    """Compare every read of ``ops`` with the fold over the same ``rows``."""
    for monitor, entity in WHO:
        for day in DAYS:
            found = ops.in_force(monitor, entity, day)
            assert found.points == _in_order(effective(rows, monitor, entity, day).values()), (monitor, entity, day)
            assert found.cut is None
        assert ops.open_proposals(monitor, entity).points == _in_order(pending(rows, monitor, entity))
        for kind, key in {(r["kind"], r["key"] or "") for r in rows}:
            newest = latest(rows, monitor, entity, kind, key)
            assert ops.newest_of(monitor, entity, kind, key) == (None if newest is None else dict(newest))
    for monitor in ("stability", "model", None):
        assert ops.open_proposals(monitor).points == _in_order(pending(rows, monitor))
    waiting = {r["change_id"] for r in pending(rows)}
    assert waiting
    for row in rows:
        found = ops.open_proposals(change_id=row["change_id"]).points
        assert {r["change_id"] for r in found} == ({row["change_id"]} & waiting)

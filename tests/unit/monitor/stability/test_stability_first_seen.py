"""When an alert was first seen, over the engine and its store in memory.

The same over the real table writer, on local Delta, is in ``test_stability_first_seen_delta.py``.
"""

from __future__ import annotations

from typing import Any

from bricksmith.monitor.stability.config import parse_config
from bricksmith.monitor.stability.engine import CheckResult, MemoryStore, check
from bricksmith.monitor.stability.tables import ALERTS, merge_rows

CONFIG = {
    "period": "month",
    "psi_limits": "fixed",
    "min_rows_per_bin": 0,
    "persistence": {"immediate_red": True},
}


def checked(
    store: Any,  # noqa: ANN401 - a store of any kind
    day: str,
    *,
    drift: bool = True,
    dataset: str = "orders",
    months: tuple[int, ...] = (0, 1, 2, 3),
    **more: Any,  # noqa: ANN401
) -> CheckResult:
    """Check ``months`` of ``dataset`` as the run of ``day`` would; with ``drift`` the ones after the second moved."""
    rows = [
        {"month": f"2026-{m + 1:02d}", "amount": float(i % 20 + (40 if drift and m > 1 else 0))}
        for m in months
        for i in range(60)
    ]
    now = f"{day}T06:00:00+00:00"
    return check(rows, parse_config({**CONFIG, **more}), store, dataset=dataset, run_id=f"run-{day}", now=now)


def in_memory(store: MemoryStore, day: str, **options: Any) -> dict[str, dict[str, Any]]:  # noqa: ANN401
    """Run a check over ``store``, keep its rows and return the stored alerts by id."""
    for kind, rows in checked(store, day, **options).tables.items():
        store.tables[kind] = merge_rows(kind, store.tables.get(kind, []), rows)
    return {r["alert_id"]: r for r in store.tables[ALERTS]}


def test_an_alert_keeps_its_first_date_and_a_new_one_takes_the_date_of_the_run() -> None:
    store = MemoryStore()
    first = in_memory(store, "2026-05-01")
    assert first
    assert {r["first_seen_at"][:10] for r in first.values()} == {"2026-05-01"}
    again = in_memory(store, "2026-05-09")
    assert {r["updated_at"][:10] for r in again.values()} == {"2026-05-09"}
    assert {r["first_seen_at"][:10] for r in again.values()} == {"2026-05-01"}
    both = in_memory(store, "2026-05-10", dataset="stock")
    assert {(r["dataset"], r["first_seen_at"][:10]) for r in both.values()} == {
        ("orders", "2026-05-01"),
        ("stock", "2026-05-10"),
    }


def test_an_alert_stored_before_the_column_has_no_first_date() -> None:
    store = MemoryStore()
    in_memory(store, "2026-05-01")
    for row in store.tables[ALERTS]:
        del row["first_seen_at"]
    assert {r["first_seen_at"] for r in in_memory(store, "2026-05-09").values()} == {None}


def test_an_alert_that_was_superseded_and_comes_back_keeps_its_first_date() -> None:
    store = MemoryStore()
    in_memory(store, "2026-05-01")
    for row in store.tables[ALERTS]:
        row["state"] = "superseded"
    back = in_memory(store, "2026-05-09")
    assert "open" in {r["state"] for r in back.values()}
    assert {r["first_seen_at"][:10] for r in back.values()} == {"2026-05-01"}
